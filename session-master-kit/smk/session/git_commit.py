"""`master.py git-commit`: the master commits the named files of a project and pushes its branch, for a project whose `git` setting is
"commit". Every check runs before the first file is staged; what is committed is compared with what was checked before the push."""
import collections
import contextlib
import fnmatch
import glob
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import threading
import time

from smk.ledger import access
from smk.base import platform_compat as PC
from smk.base.errors import KitError
from smk.base.flat import submod as _submod
from smk.project import names, registry, settings
from smk.session import git_gate, home, locking

DEFAULT_BRANCH = "main"
MAX_BYTES = 95 * 1024 * 1024
UNFINISHED = (("MERGE_HEAD", "merge"), ("rebase-merge", "rebase"), ("rebase-apply", "rebase"), ("CHERRY_PICK_HEAD", "cherry-pick"),
              ("REVERT_HEAD", "revert"))
GIT_SECONDS, PUSH_SECONDS, CHECK_SECONDS = 600, 1800, 600
LOG, LOCK = "git-commit.jsonl", "git-commit.lock"
COPY = "smk-index-"	# folder in the git folder with the copy of the index; the last commit before the run follows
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
NO_DOWNLOAD = {"GIT_NO_LAZY_FETCH": "1"}
_ARCHIVES = {}	# GitHub owner/name -> (archived, next check, pending thread)
_ARCHIVE_LOCK = threading.Lock()


def _read_archive(name):
	"""Only an explicit positive answer from the optional GitHub CLI blocks a commit."""
	result = False
	try:
		gh = shutil.which("gh")
		if gh:
			done = subprocess.run([gh, "repo", "view", name, "--json", "isArchived"], timeout=5, stdin=subprocess.DEVNULL,
			                      capture_output=True, env=dict(os.environ, GH_HOST="github.com", GH_PROMPT_DISABLED="1",
			                                                    GH_NO_UPDATE_NOTIFIER="1"), **PC.detach_kwargs())
			if done.returncode == 0:
				result = json.loads(done.stdout)["isArchived"] is True
	except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError):
		pass
	finally:
		with _ARCHIVE_LOCK:
			_ARCHIVES[name.casefold()] = result, time.monotonic() + 3600, None


def archived(name, *, wait=False):
	"""Share the hourly check across clones. A commit or a settings write waits for an outstanding answer."""
	if not name:
		return False
	key = name.casefold()
	with _ARCHIVE_LOCK:
		value, until, worker = _ARCHIVES.get(key, (False, 0, None))
		if worker is None and time.monotonic() >= until:
			worker = threading.Thread(target=_read_archive, args=(name,), daemon=True)
			_ARCHIVES[key] = value, until, worker
			worker.start()
	if worker and wait:
		worker.join(6)
		with _ARCHIVE_LOCK:
			return _ARCHIVES[key][0]
	return value


def _check_archive(folder):
	"""Refuse before running the project check or staging any file."""
	name = registry.github_repository(folder)
	if archived(name, wait=True):
		raise KitError("git-commit: %s is archived on GitHub and cannot accept commits." % name)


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
		self.light = False

	def set_light(self):
		"""light.history=true (a clone without old file contents): no git call of this run may download one."""
		code, out, err = self.run("config", "--local", "--type=bool", "--get", "light.history")
		if code not in (0, 1):	# 1: not set
			raise KitError("git-commit: cannot read the setting light.history of %s:\n%s" % (self.folder, _said(err)))
		self.light = out.strip() == b"true"
		if self.light:
			version = self.text("version") or "no version"
			if [int(n) for n in re.findall(r"\d+", version)[:3]] < [2, 45, 1]:	# before, some reads download in spite of NO_DOWNLOAD
				raise KitError("git-commit: light.history needs git 2.45.1 or later, this is: " + version)
			self.env.update(NO_DOWNLOAD)

	def run(self, *args, paths=None, seconds=GIT_SECONDS, data=b""):
		"""(exit code, standard output, error output) as bytes; PATHS, or DATA, go to git on standard input."""
		if paths is not None:
			args += ("--pathspec-from-file=-", "--pathspec-file-nul")
			data = b"".join(os.fsencode(p) + b"\0" for p in paths)
		try:	# a session of its own has no terminal: git and ssh fail instead of asking
			done = subprocess.run([self.git, *PC.GIT_SAFE, *args], cwd=self.folder, env=self.env, input=data, capture_output=True, timeout=seconds, **PC.detach_kwargs())
		except (OSError, subprocess.TimeoutExpired) as error:
			if isinstance(error, subprocess.TimeoutExpired):
				_ended()
			return -1, b"", str(error).encode("utf-8", "replace")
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


def _repository(key, name):
	"""Folder and independent policy of the project itself or one unambiguous extra repository."""
	if name is None:
		return (home.PROJECT if key == "home" else home.PROJECTS.folder(key)), policy(key)
	project = home.CONFIG if key == "home" else home.PROJECTS.rows[key]
	entries = project.get("repos", [])
	if not isinstance(entries, list):
		raise KitError("git-commit: expected a list of repos for " + key)
	choices = [(registry.repository_path(home.PROJECT, e), e) for e in entries]
	matches = [(path, e) for path, e in choices if os.path.basename(path) == name and name]
	if len(matches) != 1:
		raise KitError("git-commit: %s repository %r for %s. Repositories: %s" % (
			"ambiguous" if matches else "unknown", name, key, ", ".join(p for p, _ in choices) or "(none)"))
	path, entry = matches[0]
	projects = home.PROJECTS.places() if home.PROJECTS else registry.Places({"home": registry.canonical(home.PROJECT)})
	if projects.at(os.path.normcase(path)):
		raise KitError("git-commit: %s is a project folder. Use --project without --repo." % path)
	return path, settings.checked("git", entry.get("git"), "%s.%s." % (key, name))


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
	for left in glob.glob(os.path.join(glob.escape(git_dir), COPY + "*")):
		made = _changes(repo, "diff-tree", "-r", "-z", "--no-renames", "--no-abbrev", os.path.basename(left).split("-")[2], "HEAD")
		raise KitError("git-commit: an earlier run was killed here. When no git works in this repository, delete %s and, if it is there, index.lock beside it. %s" % (left, (
			"Its commit was made and the index holds the reverse of it: then run `git reset -q`, which brings the index to the last commit and changes no file."
			if set(made) & set(_staged(repo, "HEAD")) else "Nothing else: the index is right, a reset would only lose what is staged.")))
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
	"""(the lines of the content NEW that the file PATH of commit BEFORE does not have, whether that file cannot be read)."""
	name = "%s:%s" % (before, path)
	code, old, _ = repo.run("cat-file", "blob", name)
	lost = 1
	if code:	# a new file (1), or a content that is not in the repository (0)
		lost, _, err = repo.run("rev-parse", "--quiet", "--verify", name)
		if lost not in (0, 1):
			raise KitError("git-commit: cannot look for %s in the last commit:\n%s" % (path, _said(err)))
	known = collections.Counter(line.rstrip(b"\r") for line in old.split(b"\n"))	# a new file: no output
	out = []
	for line in new.split(b"\n"):
		line = line.rstrip(b"\r")
		if known[line]:
			known[line] -= 1
		else:
			out.append(line)
	return b"\n".join(out), lost == 0


def _load(before, path):
	"""How to get the last version of PATH that a light repository does not have."""
	return "its last version is not in this repository. To load that one file: git cat-file -e " + shlex.quote("%s:%s" % (before, path))


def _check_content(repo, before, path, size, read):
	"""Refuse a too large content and an added password, key or token; READ returns the content. True when the last version cannot be read."""
	if size > MAX_BYTES:
		raise KitError("git-commit: %s has %d MB, more than %d MB" % (path, size // (1024 * 1024), MAX_BYTES // (1024 * 1024)))
	added, lost = _added(repo, before, path, read())
	for label, pattern in SECRETS:
		if re.search(pattern, added):
			raise KitError("git-commit: likely %s in the added lines of %s%s" % (label, path, "; old lines count as added: " + _load(before, path) if lost else ""))
	return lost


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
		if _check_content(repo, before, path, int(size), lambda: content):	# git keeps CRLF only when it can see it in the last version
			code, out, err = repo.run("ls-files", "--eol", "--", *_literal([path]))
			if code or re.match(rb"i/lf +w/(crlf|mixed) +attr/(?!-text)", out):
				raise KitError(("git-commit: git would change the line ends of %s; %s\n%s" % (path, _load(before, path), _said(err))).strip())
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


def _project_check(key, repo):
	"""Run the optional `git_check` command of the project; a failure stops the commit."""
	command = home.CONFIG.get("git_check") if key == "home" else home.PROJECTS.rows[key].get("git_check")
	if command is None or command == []:
		return
	if not isinstance(command, list) or not all(isinstance(w, str) for w in command) or not command[0].strip():
		raise KitError("git-commit: git_check of %s is not a list of words" % key)
	try:
		done = subprocess.run(command, cwd=repo.folder, env={**_environment(), **(NO_DOWNLOAD if repo.light else {})}, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
		                      stderr=subprocess.STDOUT, timeout=CHECK_SECONDS)
	except subprocess.TimeoutExpired:
		raise KitError("git-commit: git_check did not end within %d seconds" % CHECK_SECONDS)
	except OSError as error:
		raise KitError("git-commit: git_check cannot run: %s" % error)
	if done.returncode:
		raise KitError("git-commit: git_check failed with exit code %d:\n%s" % (done.returncode, _said(done.stdout)))


@contextlib.contextmanager
def _own_index(repo, before, row):
	"""Let git work on a copy of the index, in the folder that this returns. The index.lock of git keeps other programs from staging and
	committing meanwhile. The copy takes the place of the index only when the commit stands: else, and after a kill, the index is as before."""
	path = repo.text("rev-parse", "--git-path", "index")
	if not path:
		raise KitError("git-commit: cannot find the index; nothing is staged")
	index = os.path.realpath(os.path.join(repo.folder, path))
	try:
		os.close(os.open(index + ".lock", os.O_CREAT | os.O_EXCL | os.O_WRONLY))
	except OSError as error:
		raise KitError("git-commit: the index is in use; nothing is staged: %s" % error)
	try:
		with tempfile.TemporaryDirectory(prefix="%s%s-" % (COPY, before), dir=os.path.dirname(index), ignore_cleanup_errors=True) as folder:
			own = repo.env["GIT_INDEX_FILE"] = shutil.copy2(index, os.path.join(folder, "index"))	# with its time: git compares it with those of the files
			try:
				yield folder
			finally:
				repo.env["GIT_INDEX_FILE"] = own
				head = repo.text("rev-parse", "HEAD")
				if row["commit"] or head != before and head and not repo.run("diff-index", "--cached", "--quiet", head)[0]:	# or ended after the commit
					PC.replace_atomic(own, index)
				elif head != before:
					print("git-commit: WARNING: the last commit changed during the run, look at the index before any commit")
				del repo.env["GIT_INDEX_FILE"]
	except OSError as error:
		raise KitError("git-commit: NOTHING PUSHED, cannot copy or replace the index: %s%s" % (
			error, "\nCommit %s stays in the local repository." % row["commit"][:12] if row["commit"] else ""))
	finally:
		with contextlib.suppress(FileNotFoundError):
			os.unlink(index + ".lock")


def _make_commit(repo, folder, files, message):
	"""`git commit` of the index. With a light history it reads a second copy in FOLDER, where all entries but FILES are marked as not in the
	work tree: git downloads the contents of all others that are missing."""
	options = []
	if repo.light:
		code, out, err = repo.run("ls-files", "-z")
		if code == 0:
			repo.env["GIT_INDEX_FILE"] = shutil.copy2(repo.env["GIT_INDEX_FILE"], os.path.join(folder, "marked"))
			others = b"".join(name + b"\0" for name in out.split(b"\0")[:-1] if os.fsdecode(name) not in files)
			code, out, err = repo.run("update-index", "--skip-worktree", "-z", "--stdin", data=others)
		if code:
			return code, out, err
		options = ["-c", "sparse.expectFilesOutsideOfPatterns=true"]	# else git takes the marks off files that are there
	return repo.run(*options, "commit", "-q", "-m", message)	# without paths: the index, not the work tree


def _commit(repo, before, files, found, message, row):
	"""Stage FILES in a copy of the index, check what is staged, commit it and compare the commit; return its id."""
	stage = [p for p in files if any(c[1] != " " for c in found[p])]	# the others are staged already
	with _own_index(repo, before, row) as folder:
		if stage:
			code, out, err = repo.run("add", "-A", "-f", paths=_literal(stage))	# files as status lists them: -f for tracked ones in ignored folders
			if code:
				raise KitError("git-commit: staging failed:\n" + _said(out, err))
		staged = _check_staged(repo, before, files)
		code, out, err = _make_commit(repo, folder, set(files), message)
		now = _staged(repo, before)
		note = "\nA hook changed the index, that is not kept: " + _differences(now, staged) if now != staged else ""
		if code:
			raise KitError("git-commit: the commit failed:\n" + _said(out, err) + note)
		after = row["commit"] = repo.text("rev-parse", "HEAD")
		if not after:
			raise KitError("git-commit: committed, but the commit cannot be read; nothing pushed")
		if repo.light:	# the marked copy goes: what a hook changed since the commit into the other one
			late = _staged(repo, after)
			if err.strip():	# also a refusal of git to let a hook stage a marked file
				print("git-commit: git and its hooks said:\n" + _said(err))
			repo.env["GIT_INDEX_FILE"] = os.path.join(folder, "index")
			repo.run("update-index", "-z", "--index-info", data=b"".join(os.fsencode("%s %s\t%s\0" % (*entry, p)) for p, entry in late.items()))
			if _staged(repo, before) != now:
				print("git-commit: WARNING: what a hook changed is not in the index: " + _differences(_staged(repo, before), now))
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
				raise KitError("git-commit: NOTHING PUSHED, %s. The commit is undone; the work tree is as it is now.%s" % (wrong, note))
		raise KitError("git-commit: NOTHING PUSHED, %s. Commit %s STAYS in the local repository; check it before any push." % (wrong, after[:12]))


def _record(number, key, row):
	"""Add one line about this run to the log in the state folder: no message text and no file content."""
	try:
		PC.state_files().append_jsonl(os.path.join(home.STATE, LOG), [dict(time=int(time.time()), task=number, project=key, **row)])
	except OSError as error:
		print("git-commit: WARNING: the run is not in the log: %s" % error)


def run(number, project, message, paths, dry_run=False, with_earlier=False, repo_name=None):
	"""Check, commit and push PATHS of PROJECT for task NUMBER; raises KitError with the reason when it stops."""
	row = dict(commit=None, files=0, result="refused")
	if repo_name is not None:
		row["repo"] = repo_name
	os.makedirs(home.STATE, exist_ok=True)
	key = project or "home"
	try:
		_claimed()
		key = _project(project)
		folder, mode = _repository(key, repo_name)
		if mode != "commit":
			raise KitError('git-commit: the "git" setting of %s is not "commit"' % (key if repo_name is None else folder))
		title = _title(number, key)
		if not paths:
			raise KitError("git-commit: name at least one path after --")
		if message is not None and not message.strip():
			raise KitError("git-commit: the message is empty")
		message = message if message is not None else "T%d: %s" % (number, title)
		repo = _Repository(folder)
		_check_archive(folder)
		repo.set_light()
		if not dry_run and repo_name is None:
			_project_check(key, repo)	# may take long: everything about the repository is read after it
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
	# light history: packing must not ask for old versions; git drops --no-thin for https, pack.window=0 (no deltas) holds for every remote
	code, out, err = repo.run(*(["-c", "pack.window=0"] if repo.light else []), "push", "--no-follow-tags", *(["--no-thin"] if repo.light else []),
	                          remote, "%s:%s" % (commit, branch), seconds=PUSH_SECONDS)
	if code:
		raise KitError("git-commit: PUSH FAILED. Commit %s stays in the local repository; nothing is retried or reset. "
		               "The same command with --with-earlier pushes it.\n%s" % (commit[:12], _said(out, err)))
	row["result"] = "pushed"
	if files:
		print("Committed %s (%d file(s)) and pushed to %s %s." % (commit[:12], len(files), remote, branch))
	else:
		print("Nothing to commit; pushed %d earlier commit(s) to %s %s." % (len(earlier), remote, branch))
