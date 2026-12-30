"""`master.py git-commit`: the master commits the named files of a project and pushes its branch, for a project whose `git` setting is
"commit". Every check runs before the first file is staged; what is committed is compared with what was checked before the push."""
import collections
import fnmatch
import os
import re
import shutil
import subprocess
import time

from smk.ledger import access
from smk.base import platform_compat as PC
from smk.base.errors import KitError
from smk.base.flat import submod as _submod
from smk.project import names, settings
from smk.session import git_gate, home, locking

DEFAULT_BRANCH = "main"
MAX_BYTES = 95 * 1024 * 1024
UNFINISHED = (("MERGE_HEAD", "merge"), ("rebase-merge", "rebase"), ("rebase-apply", "rebase"), ("CHERRY_PICK_HEAD", "cherry-pick"),
              ("REVERT_HEAD", "revert"))
GIT_SECONDS, PUSH_SECONDS, CHECK_SECONDS = 600, 1800, 600
LOG, LOCK = "git-commit.jsonl", "git-commit.lock"
LOGIN_FILES = (".env", ".env.*", "auth.json", "*oauth*.json", "*credentials*", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519",
               "*.pem", "*.key", "*.p12", "*.pfx", "*.ppk")	# compared with the lower-case file name
SECRETS = (
	("private key block", rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY"),
	("cloud access key", rb"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
	("cloud API key", rb"\bAIza[0-9A-Za-z_-]{35}"),
	("cloud storage key", rb"AccountKey=[A-Za-z0-9+/=]{40,}"),
	("access token", rb"\b(?:gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{50}|glpat-[A-Za-z0-9_-]{20}|xox[abprs]-[A-Za-z0-9-]{10})"),
	("API key", rb"\bsk-[A-Za-z0-9_-]{32}"),
)
# the only GIT_ variables of the caller that git and its hooks get: transport, configuration files and identity
_USER_VARIABLES = ("GIT_SSH", "GIT_SSH_COMMAND", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM", "GIT_AUTHOR_NAME",
                   "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")


def _environment(keep=()):
	"""The environment without any GIT_ variable but those in KEEP."""
	return {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k in keep}


def _claimed():
	"""Refuse a caller that does not hold the master claim now; the claim lock is not held while git runs."""
	with git_gate.master_only("git-commit"):
		pass


def _ended():
	"""Say that a git that was ended may have left its lock file."""
	print("git-commit: WARNING: git was ended (time limit or kill); .git/index.lock may be left: look at it, this command does not delete it.")


def _literal(paths):
	"""PATHS as pathspecs that git takes literally."""
	return [":(literal)" + p for p in paths]


def git_program():
	"""The path of git, or None."""
	return shutil.which("git")


def git(argv, cwd, seconds, program="git", **kw):
	"""Run PROGRAM with the safe options and ARGV in CWD, output captured. For reads outside this module."""
	return subprocess.run([program, *PC.GIT_SAFE, *argv], cwd=cwd, capture_output=True, timeout=seconds, **kw)


class _Repository:
	"""Git in one folder, without a shell and without a terminal to prompt on."""

	def __init__(self, folder):
		"""Find git and drop the variables that would point it elsewhere or change what hooks see."""
		self.folder, self.git = folder, shutil.which("git")
		if not self.git:
			raise KitError("git-commit: no git program on PATH")
		self.env = _environment(_USER_VARIABLES)

	def run(self, *args, paths=None, seconds=GIT_SECONDS):
		"""(exit code, standard output, error output) as bytes; PATHS go to git on standard input."""
		if paths is not None:
			args += ("--pathspec-from-file=-", "--pathspec-file-nul")
		data = b"" if paths is None else b"".join(os.fsencode(p) + b"\0" for p in paths)
		try:	# a session of its own has no terminal: git and ssh fail instead of asking
			done = subprocess.run([self.git, *PC.GIT_SAFE, *args], cwd=self.folder, env=self.env, input=data, capture_output=True, timeout=seconds, **PC.detach_kwargs())
		except (OSError, subprocess.TimeoutExpired) as error:
			if isinstance(error, subprocess.TimeoutExpired):
				_ended()
			return 1, b"", str(error).encode("utf-8", "replace")
		if done.returncode < 0:
			_ended()
		return done.returncode, done.stdout, done.stderr

	def text(self, *args):
		"""Output of a call as one line, or None when it failed."""
		code, out, _ = self.run(*args)
		return os.fsdecode(out).strip() if code == 0 else None


def _said(*outputs):
	"""The end of the output of a program, for a message."""
	return "\n".join(o.decode("utf-8", "replace").strip() for o in outputs if o.strip())[-4000:]


def policy(key):
	"""The `git` setting of project KEY: "read-only" (also for none and for a wrong value), "deny" or "commit"."""
	if key == "home":
		return settings.checked("git", home.CONFIG.get("git"))
	return settings.checked("git", home.PROJECTS.rows[key].get("git"), "projects.%s." % key)


def _project(name):
	"""The project key of `--project NAME` (a key, listed name or alias); without one the home."""
	key = name or "home"
	config = home.CONFIG
	if name and (config.get("projects") or "project_aliases" in config):
		listed = names.of(config, home.PROJECT)
		if listed and listed.find(key):
			key = listed.key(key)
	if key != "home" and not (home.PROJECTS and key in home.PROJECTS.rows):
		raise KitError("git-commit: unknown project: " + str(name))
	return key


def _title(number, key):
	"""The title of task NUMBER, which has to exist and belong to project KEY."""
	ledger = access.current(_submod)
	_, opened, done = ledger.t_load()
	block = next((e for e in [*opened, *done] if ledger.t_num(e) == number), None)
	if block is None:
		raise KitError("git-commit: task T%d does not exist" % number)
	owner = ledger.q_field(block, "Project ID") or "home"
	if owner != key:
		raise KitError("git-commit: T%d belongs to project %s, not %s" % (number, owner, key))
	return ledger.q_title(block)


def _check_state(repo):
	"""Refuse a folder that is not the top of a repository, another branch than the default one and an unfinished git operation."""
	top = repo.text("rev-parse", "--show-toplevel")
	if not top or not os.path.samefile(top, repo.folder):
		raise KitError("git-commit: %s is not the top folder of a git repository" % repo.folder)
	branch = repo.text("symbolic-ref", "--quiet", "--short", "HEAD")
	if branch != DEFAULT_BRANCH:
		raise KitError("git-commit: the repository is on %s, not on %s" % (branch or "no branch", DEFAULT_BRANCH))
	git_dir = os.path.join(repo.folder, repo.text("rev-parse", "--git-dir"))
	for name, label in UNFINISHED:
		if os.path.exists(os.path.join(git_dir, name)):
			raise KitError("git-commit: the repository is in the middle of: " + label)
	return os.path.realpath(top)


def _status(repo):
	"""{path: [XY, ...]} of everything that differs from the last commit; a new folder is listed file by file."""
	code, out, err = repo.run("status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames")
	if code:
		raise KitError("git-commit: cannot read the repository:\n" + _said(err))
	found = {}
	for row in out.split(b"\0"):
		if row:
			found.setdefault(os.fsdecode(row[3:]), []).append(row[:2].decode("ascii", "replace"))
	return found


def _select(repo, root, found, paths):
	"""(changed files that PATHS name, paths without any); relative ones count from the project's folder; refuses an ignored or outside path."""
	selected, unchanged = set(), []
	for path in paths:
		if not path:
			raise KitError("git-commit: an empty path names nothing")
		full = os.path.normpath(os.path.join(root, path))
		if full != root:	# a link is committed as a link: only its folder is resolved
			full = os.path.join(os.path.realpath(os.path.dirname(full)), os.path.basename(full))
		try:
			rel = PC.posix_path(os.path.relpath(full, root))
		except ValueError:
			rel = ".."
		if rel == ".." or rel.startswith("../") or rel.split("/")[0].lower() == ".git":
			raise KitError("git-commit: outside the repository: " + path)
		hits = [p for p in found if rel == "." or p == rel or p.startswith(rel + "/")]
		if not hits:
			if repo.run("check-ignore", "-q", "--", "./" + rel)[0] == 0:
				raise KitError("git-commit: ignored by git, not committed: " + path)
			unchanged.append(path)
		selected.update(hits)
	return sorted(selected), unchanged


def _check_index(found, files):
	"""Refuse unfinished conflicts and staged changes that are not part of this commit."""
	conflicts = [p for p, codes in found.items() if any("U" in c or c in ("AA", "DD") for c in codes)]
	if conflicts:
		raise KitError("git-commit: unresolved conflict in: " + ", ".join(sorted(conflicts)))
	others = sorted(p for p, codes in found.items() if p not in files and any(c[0] not in " ?" for c in codes))
	if others:
		raise KitError("git-commit: already staged but not named: " + ", ".join(others))
	partly = [p for p in files if any(c[0] not in " ?" for c in found[p]) and any(c[1] != " " for c in found[p])]
	if partly:
		raise KitError("git-commit: staged by hand and changed again, stage or unstage first: " + ", ".join(partly))


def _added(repo, before, path, new):
	"""The lines of the content NEW that the file PATH of commit BEFORE does not have."""
	_, old, _ = repo.run("cat-file", "blob", "%s:%s" % (before, path))
	known = collections.Counter(line.rstrip(b"\r") for line in old.split(b"\n"))	# a new file: no output
	out = []
	for line in new.split(b"\n"):
		line = line.rstrip(b"\r")
		if known[line]:
			known[line] -= 1
		else:
			out.append(line)
	return b"\n".join(out)


def _check_content(repo, before, path, size, read):
	"""Refuse a too large content and an added password, key or token; READ returns the content."""
	if size > MAX_BYTES:
		raise KitError("git-commit: %s has %d MB, more than %d MB" % (path, size // (1024 * 1024), MAX_BYTES // (1024 * 1024)))
	added = _added(repo, before, path, read())
	for label, pattern in SECRETS:
		if re.search(pattern, added):
			raise KitError("git-commit: likely %s in the added lines of %s" % (label, path))


def _read(full):
	"""The content of file FULL as git stores it: of a link its text."""
	if os.path.islink(full):
		return os.fsencode(os.readlink(full))
	with open(full, "rb") as stream:
		return stream.read()


def _check_file(repo, before, root, path):
	"""(size, kind) of one file of the commit; refuses a too large file, a login file and an added password, key or token."""
	full = os.path.join(root, path)
	if not os.path.lexists(full):
		return 0, "deleted"
	if os.path.isdir(full) and not os.path.islink(full):
		raise KitError("git-commit: a repository of its own, not committed: " + path)
	size = os.lstat(full).st_size
	name = os.path.basename(path).lower()
	if any(fnmatch.fnmatchcase(name, pattern) for pattern in LOGIN_FILES):
		raise KitError("git-commit: %s has the name of a login or key file" % path)
	_check_content(repo, before, path, size, lambda: _read(full))
	return size, "file"


def _changes(repo, *args):
	"""{path: (mode, content id)} of the raw output of `git diff-index` or `git diff-tree`."""
	code, out, err = repo.run(*args)
	if code:
		raise KitError("git-commit: cannot compare what is committed:\n" + _said(err))
	rows = out.split(b"\0")
	return {os.fsdecode(path): (meta.split()[1].decode(), meta.split()[3].decode()) for meta, path in zip(rows[::2], rows[1::2])}


def _staged(repo, against):
	"""What the index holds differently from the commit or tree AGAINST."""
	return _changes(repo, "diff-index", "--cached", "-z", "--no-renames", "--no-abbrev", "--ignore-submodules=none", against)


def _differences(one, other):
	"""The names of the files that two results of _changes do not agree on."""
	return ", ".join(sorted(p for p in {*one, *other} if one.get(p) != other.get(p)))


def _check_staged(repo, before, files):
	"""Check the contents that are about to be committed, as the index holds them; return them."""
	staged = _staged(repo, before)
	if set(staged) != set(files):
		raise KitError("git-commit: what is staged is not what was checked: " + ", ".join(sorted(set(staged) ^ set(files))))
	for path, (mode, oid) in staged.items():
		if mode == "000000":
			continue
		if mode == "160000":
			raise KitError("git-commit: a repository of its own, not committed: " + path)
		size = repo.text("cat-file", "-s", oid)
		code, content, err = repo.run("cat-file", "blob", oid)
		if size is None or code:
			raise KitError("git-commit: cannot read what is staged of %s:\n%s" % (path, _said(err)))
		_check_content(repo, before, path, int(size), lambda: content)
	return staged


def _upstream(repo):
	"""(remote, branch there, last commit, commits up to it that are not pushed yet as "id subject")."""
	remote = repo.text("config", "--get", "branch.%s.remote" % DEFAULT_BRANCH)
	merge = repo.text("config", "--get", "branch.%s.merge" % DEFAULT_BRANCH)
	before = repo.text("rev-parse", "HEAD")
	code, out, _ = repo.run("log", "--format=%h %s", "@{u}..%s" % before)
	if not remote or not merge or not before or code:
		raise KitError("git-commit: %s has no upstream to push to" % DEFAULT_BRANCH)
	return remote, merge, before, out.decode("utf-8", "replace").splitlines()


def _project_check(key, folder):
	"""Run the optional `git_check` command of the project; a failure stops the commit."""
	command = home.CONFIG.get("git_check") if key == "home" else home.PROJECTS.rows[key].get("git_check")
	if command is None or command == []:
		return
	if not isinstance(command, list) or not all(isinstance(w, str) for w in command) or not command[0].strip():
		raise KitError("git-commit: git_check of %s is not a list of words" % key)
	try:
		done = subprocess.run(command, cwd=folder, env=_environment(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
		                      stderr=subprocess.STDOUT, timeout=CHECK_SECONDS)
	except subprocess.TimeoutExpired:
		raise KitError("git-commit: git_check did not end within %d seconds" % CHECK_SECONDS)
	except OSError as error:
		raise KitError("git-commit: git_check cannot run: %s" % error)
	if done.returncode:
		raise KitError("git-commit: git_check failed with exit code %d:\n%s" % (done.returncode, _said(done.stdout)))


def _unstage(repo, tree, before, stage, mine):
	"""Put the index entries that differ from TREE back. After a commit of someone else only those that are still as this run
	staged them (MINE) and that the commit did not change; the others are named. The work tree is not touched."""
	try:
		now = _staged(repo, tree)
		head = repo.text("rev-parse", "HEAD")
		ours = sorted(now)
		if head != before:
			theirs = _changes(repo, "diff-tree", "-r", "-z", "--no-renames", "--no-abbrev", before, head or "")
			ours = [p for p in ours if p in mine and now[p] == mine[p] and p not in theirs]
		left = sorted(set(now) - set(ours))
		if ours and repo.run("reset", "-q", tree, paths=_literal(ours))[0]:
			left = sorted(now)
	except KitError:
		left = stage
	if left:
		print("git-commit: WARNING: not unstaged, look at the index before any commit: " + ", ".join(left))


def _commit(repo, before, files, found, message, row):
	"""Stage FILES, check what is staged, commit it and compare the commit; return its id. A failure takes back the staging."""
	stage = [p for p in files if any(c[1] != " " for c in found[p])]	# the others are staged already
	tree = repo.text("write-tree")	# the index as it is now
	if not tree:
		raise KitError("git-commit: cannot save the index; nothing is staged")
	mine = {}	# the index entries that this run made
	try:
		if stage:
			code, out, err = repo.run("add", "-A", "-f", paths=_literal(stage))	# files as status lists them: -f for tracked ones in ignored folders
			mine = {p: entry for p, entry in _staged(repo, tree).items() if p in stage}
			if code:
				raise KitError("git-commit: staging failed:\n" + _said(out, err))
		staged = _check_staged(repo, before, files)
		code, out, err = repo.run("commit", "-q", "-m", message)	# without paths: the index, not the work tree
		if code:
			raise KitError("git-commit: the commit failed:\n" + _said(out, err))
	except BaseException:
		_unstage(repo, tree, before, stage, mine)
		raise
	after = row["commit"] = repo.text("rev-parse", "HEAD")
	if not after:
		raise KitError("git-commit: committed, but the commit cannot be read; nothing pushed")
	on_top = ((repo.text("rev-list", "--parents", "-n", "1", after) or "").split()[1:] == [before]
	          and repo.text("symbolic-ref", "--quiet", "--short", "HEAD") == DEFAULT_BRANCH)
	wrong = "another commit or branch came in between"
	if on_top:
		committed = _changes(repo, "diff-tree", "-r", "-z", "--no-renames", "--no-abbrev", "--ignore-submodules=none", before, after)
		if committed == staged:
			return after
		wrong = "the commit differs in: " + _differences(committed, staged)
		if not repo.run("update-ref", "refs/heads/" + DEFAULT_BRANCH, before, after)[0]:
			row["commit"] = None
			_unstage(repo, tree, before, stage, mine)
			raise KitError("git-commit: NOTHING PUSHED, %s. The commit is undone; the work tree is as it is now." % wrong)
	raise KitError("git-commit: NOTHING PUSHED, %s. Commit %s STAYS in the local repository; check it before any push." % (wrong, after[:12]))


def _record(number, key, row):
	"""Add one line about this run to the log in the state folder: no message text and no file content."""
	try:
		PC.state_files().append_jsonl(os.path.join(home.STATE, LOG), [dict(time=int(time.time()), task=number, project=key, **row)])
	except OSError as error:
		print("git-commit: WARNING: the run is not in the log: %s" % error)


def run(number, project, message, paths, dry_run=False, with_earlier=False):
	"""Check, commit and push PATHS of PROJECT for task NUMBER; raises KitError with the reason when it stops."""
	row = dict(commit=None, files=0, result="refused")
	os.makedirs(home.STATE, exist_ok=True)
	key = project or "home"
	try:
		_claimed()
		key = _project(project)
		if policy(key) != "commit":
			raise KitError('git-commit: the "git" setting of %s is not "commit"' % key)
		title = _title(number, key)
		if not paths:
			raise KitError("git-commit: name at least one path after --")
		if message is not None and not message.strip():
			raise KitError("git-commit: the message is empty")
		message = message if message is not None else "T%d: %s" % (number, title)
		repo = _Repository(home.PROJECT if key == "home" else home.PROJECTS.folder(key))
		if not dry_run:
			_project_check(key, repo.folder)	# may take long: everything about the repository is read after it
		with open(os.path.join(home.STATE, LOCK), "a+") as lock:
			locking.lock_ex(lock)	# one run at a time
			_commit_and_push(repo, message, paths, dry_run, with_earlier, row)
	finally:
		_record(number, key, row)


def _commit_and_push(repo, message, paths, dry_run, with_earlier, row):
	"""The part of a run that reads and changes the repository; fills the log ROW."""
	root = _check_state(repo)
	remote, branch, before, earlier = _upstream(repo)
	found = _status(repo)
	files, unchanged = _select(repo, root, found, paths)
	if unchanged and (files or not (with_earlier and earlier)):	# only unpushed commits: nothing has to be changed
		waiting = "" if with_earlier or not earlier else "\n%d commit(s) are not pushed yet; --with-earlier pushes them:\n%s" % (
			len(earlier), "\n".join(earlier))
		raise KitError("git-commit: nothing changed at: " + unchanged[0] + waiting)
	_check_index(found, files)
	checked = [(path,) + _check_file(repo, before, root, path) for path in files]
	row["files"] = len(files)
	for line in earlier:
		print("Not pushed yet: " + line)
	if dry_run:
		row["result"] = "dry-run"
		for path, size, kind in checked:
			print("  %s  %s" % ("deleted" if kind == "deleted" else "%d bytes" % size, path))
		print("Message: " + message)
		print("Target: %s %s, %d file(s). Dry run: nothing is changed; git_check was not run." % (remote, branch, len(files)))
		if earlier and not with_earlier:
			print("A real run needs --with-earlier for the commits listed above.")
		return
	if earlier and not with_earlier:
		raise KitError("git-commit: %d commit(s) are not pushed yet (listed above); --with-earlier pushes them too" % len(earlier))
	_claimed()	# again: git_check and the wait for the lock take time
	if files:
		row["result"] = "commit-failed"
		commit = _commit(repo, before, files, found, message, row)
	else:
		commit = row["commit"] = before
	row["result"] = "push-failed"
	try:
		_claimed()
	except KitError as error:
		raise KitError("%s\ngit-commit: nothing pushed; commit %s stays in the local repository." % (error, commit[:12]))
	code, out, err = repo.run("push", "--no-follow-tags", remote, "%s:%s" % (commit, branch), seconds=PUSH_SECONDS)
	if code:
		raise KitError("git-commit: PUSH FAILED. Commit %s stays in the local repository; nothing is retried or reset. "
		               "The same command with --with-earlier pushes it.\n%s" % (commit[:12], _said(out, err)))
	row["result"] = "pushed"
	if files:
		print("Committed %s (%d file(s)) and pushed to %s %s." % (commit[:12], len(files), remote, branch))
	else:
		print("Nothing to commit; pushed %d earlier commit(s) to %s %s." % (len(earlier), remote, branch))
