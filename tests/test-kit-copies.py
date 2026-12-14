#!/usr/bin/env python3
"""Parallel working copies tests (any OS with git, Python 3.8+, stdlib only): `copy` (registry, idempotent, config folder,
existing clones), `copies`, `merge-copies` (temporary-index export with new/binary/deleted files, 3-way apply without a commit,
skip when already applied, following files and folders the target renamed, renamed on both sides, conflicts with resume after
the resolution, unstaged target files, files new on both sides, files deleted in the target, failing tests, --force, --dry-run,
--test-end, config test command, compact output, --keep-both, test-kit.sh summary run, unregistered clones), `procs` showing the copy folder and usage errors.
Usage: python3 test-kit-copies.py KIT_PROJECT_ROOT"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
T = tempfile.mkdtemp(prefix="kitcopies-")
fails = 0
GIT_ENV = {"GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.invalid", "GIT_COMMITTER_NAME": "Test",
           "GIT_COMMITTER_EMAIL": "test@example.invalid", "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}
PASS_CMD = [sys.executable, "-c", "import sys; sys.exit(0)"]
FAIL_CMD = [sys.executable, "-c", "import sys; print('boom'); sys.exit(3)"]


def ok(cond, what, detail=""):
	"""Print PASS/FAIL for one check (DETAIL, e.g. the command output, only on FAIL) and count failures."""
	global fails
	print(("PASS " if cond else "FAIL ") + what)
	if not cond:
		fails += 1
		if detail:
			print("    " + detail.replace("\n", "\n    "))


def project():
	"""Return (project dir, state dir, env) of a fresh isolated copy of the kit."""
	p = os.path.join(T, "p")
	P = os.path.join(p, "proj")
	shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
	os.makedirs(os.path.join(P, ".claude"), exist_ok=True)
	d = os.path.join(p, "docs")
	os.makedirs(d)
	state = os.path.join(p, "state")
	env = dict(os.environ, CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=state, SESSION_MASTER_DIR=state, CLAUDE_SESSION_PID=str(os.getpid()),
	           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_QUESTIONS_FILE=os.path.join(d, "q.md"),
	           MASTER_TASKS_FILE=os.path.join(d, "t.md"), MASTER_LEDGER_FILE=os.path.join(d, "ledger.jsonl"),
	           SESSION_MASTER_KIT_LEDGER_OK="1", PYTHONIOENCODING="utf-8", **GIT_ENV)
	return P, state, env


P, STATE, ENV = project()


def run(*args):
	"""Run master.py with ARGS (merge-copies gets --verbose: the older checks look for detail lines); return (exit code, output)."""
	if args and args[0] == "merge-copies":
		args = args + ("--verbose",)
	return run_raw(*args)


def run_raw(*args):
	"""Run master.py with exactly ARGS in the isolated project; return (exit code, stdout + stderr)."""
	r = subprocess.run([sys.executable, "-I", os.path.join(P, "session-master-kit", "master.py")] + list(args),
	                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ENV, cwd=P, timeout=300)
	return r.returncode, r.stdout.decode("utf-8", "replace")


def git(repo, *args):
	"""Run git in REPO and return its stdout (raises on failure)."""
	r = subprocess.run(["git", "-C", repo] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=dict(os.environ, **GIT_ENV))
	if r.returncode != 0:
		raise RuntimeError("git %s: %s" % (" ".join(args), r.stderr.decode("utf-8", "replace")))
	return r.stdout.decode("utf-8", "replace")


def write(path, text, mode="w"):
	"""Write TEXT (str or bytes) to PATH, creating folders."""
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, mode + ("b" if isinstance(text, bytes) else "")) as f:
		f.write(text)


def read(path):
	"""Return the text of PATH."""
	with open(path, encoding="utf-8") as f:
		return f.read()


def registry():
	"""Return the copies registry of the isolated state dir."""
	with open(os.path.join(STATE, "copies.json"), encoding="utf-8") as f:
		return json.load(f)


def commit_all(repo, msg):
	"""Stage everything and commit in REPO (the test plays the role of whoever commits merged work)."""
	git(repo, "add", "-A")
	git(repo, "commit", "-q", "-m", msg)


LINES = "".join("line %d\n" % i for i in range(1, 21))
R = os.path.join(T, "target")
os.makedirs(R)
git(R, "init", "-q")
write(os.path.join(R, "lib", "a.py"), LINES)
write(os.path.join(R, "lib", "b.py"), "b1\nb2\nb3\n")
write(os.path.join(R, "docs", "x.md"), "# x\n")
write(os.path.join(R, "keep.txt"), "keep\n")
write(os.path.join(R, ".gitignore"), "*.log\n")
commit_all(R, "base")
BASE = git(R, "rev-parse", "HEAD").strip()

# ---- copy / copies ----
rc, out = run("copy", "job1", "--source", R)
C1 = os.path.join(STATE, "copies", "job1", "repo")
ok(rc == 0 and "copy: " + C1 in out and os.path.isfile(os.path.join(C1, "lib", "a.py")), "copy JOB clones the source into <state>/copies/JOB/repo", out)
e = registry().get("job1") or {}
ok(e.get("base") == BASE and os.path.realpath(e.get("source")) == os.path.realpath(R) and e.get("path") == C1, "registry records path, source and base")
rc, out = run("copy", "job1", "--source", R)
ok(rc == 0 and out.startswith("exists: ") and BASE[:7] in out, "copy JOB again reports the existing copy")
write(os.path.join(R, "keep.txt"), "keep\nuncommitted\n")
C2 = os.path.join(T, "custom", "job2")
rc, out = run("copy", "job2", "--source", R, "--dest", C2)
ok(rc == 0 and "1 uncommitted change(s)" in out and read(os.path.join(C2, "keep.txt")) == "keep\n", "copy holds the committed HEAD only and says so")
git(R, "checkout", "-q", "--", "keep.txt")
for j in ("job3", "job4", "job7", "job8"):
	run("copy", j, "--source", R)
rc, out = run("copy", "bad/name")
ok(rc == 2, "copy refuses a job name with a slash")
rc, out = run("copy", "jobz", "--source", T)
ok(rc == 1 and "not a git work tree" in out, "copy refuses a source that is not a git work tree")
rc, out = run("copies")
ok(rc == 0 and all(j + ": " in out for j in ("job1", "job2", "job3", "job4")), "copies lists the registered copies")

# ---- job1: changed, new, binary, ignored files; export leaves the copy alone ----
write(os.path.join(C1, "lib", "a.py"), LINES.replace("line 2\n", "line 2 job1\n"))
write(os.path.join(C1, "lib", "new1.py"), "new1\n")
write(os.path.join(C1, "img.bin"), bytes(range(256)) * 4)
write(os.path.join(C1, "debug.log"), "ignored\n")
rc, out = run("merge-copies", "job1", "--target", R, "--test", " ".join('"%s"' % a for a in PASS_CMD))
staged = git(R, "diff", "--cached", "--name-only").split()
ok(rc == 0 and "tests: PASS" in out and "nothing committed" in out, "merge-copies applies job1 and runs the tests", out)
ok(sorted(staged) == ["img.bin", "lib/a.py", "lib/new1.py"], "changed, new and binary files are staged in the target, ignored ones are not: %s" % staged)
ok(git(R, "rev-parse", "HEAD").strip() == BASE, "merge-copies does not commit")
ok(open(os.path.join(R, "img.bin"), "rb").read() == bytes(range(256)) * 4, "binary file arrives byte-exact")
ok(git(C1, "status", "--porcelain").count("??") == 2 and git(C1, "diff", "--cached", "--name-only") == "", "the copy's own index is untouched by the export")
ok(os.path.isfile(os.path.join(STATE, "copies", "patches", "job1.patch")), "patch file kept in <state>/copies/patches/")
ok((registry()["job1"].get("merge") or {}).get("state") == "applied", "registry records the applied merge")
rc, out = run("merge-copies", "job1", "--target", R, "--no-test")
ok(rc == 0 and "already applied" in out, "a rerun skips an already applied copy")
commit_all(R, "job1")

# ---- the target moves lib/ to src/ and renames b.py; job2 follows ----
git(R, "mv", "lib", "src")
git(R, "mv", os.path.join("src", "b.py"), os.path.join("src", "bee.py"))
commit_all(R, "move lib to src")
write(os.path.join(C2, "lib", "a.py"), LINES.replace("line 15\n", "line 15 job2\n"))
write(os.path.join(C2, "lib", "c.py"), "c\n")
write(os.path.join(C2, "lib", "b.py"), "b1\nb2 job2\nb3\n")
os.remove(os.path.join(C2, "docs", "x.md"))
rc, out = run("merge-copies", "job2", "--target", R, "--no-test")
ok(rc == 0 and "followed the target's rename -> src/a.py" in out and "moved folder -> src/c.py" in out, "job2 follows the renamed file and the moved folder", out)
ok("line 15 job2" in read(os.path.join(R, "src", "a.py")) and "line 2 job1" in read(os.path.join(R, "src", "a.py")), "job2's change lands in src/a.py next to job1's")
ok(read(os.path.join(R, "src", "bee.py")) == "b1\nb2 job2\nb3\n" and os.path.isfile(os.path.join(R, "src", "c.py")), "renamed file and new file in the moved folder")
ok(not os.path.exists(os.path.join(R, "docs", "x.md")) and not os.path.exists(os.path.join(R, "lib")), "deletion applied, old folder not recreated")
commit_all(R, "job2")

# ---- job3 conflicts with job1 on line 2; stop, rerun before and after the resolution ----
C3 = os.path.join(STATE, "copies", "job3", "repo")
write(os.path.join(C3, "lib", "a.py"), LINES.replace("line 2\n", "line 2 job3\n"))
rc, out = run("merge-copies", "job3", "job4", "--target", R, "--no-test")
ok(rc == 1 and "STOPPED" in out and "WITH CONFLICTS in src/a.py" in out and "job4" not in out.split("STOPPED")[1], "a conflict stops the merge with the file named", out)
ok("<<<<<<<" in read(os.path.join(R, "src", "a.py")) and (registry()["job3"].get("merge") or {}).get("state") == "conflict", "conflict markers in the target; registry state conflict")
rc, out = run("merge-copies", "job3", "job4", "--target", R, "--no-test")
ok(rc == 1 and "still unresolved" in out, "rerun before the resolution refuses")
write(os.path.join(R, "src", "a.py"), LINES.replace("line 2\n", "line 2 job1 job3\n").replace("line 15\n", "line 15 job2\n"))
git(R, "add", "src/a.py")
rc, out = run("merge-copies", "job3", "job4", "--target", R, "--test", " ".join('"%s"' % a for a in PASS_CMD))
ok(rc == 0 and "had conflicts earlier, now resolved" in out and "job4: no changes" in out and "tests: PASS" in out, "rerun after the resolution resumes, tests the resolution, skips an unchanged copy", out)
commit_all(R, "job3")

# ---- unstaged target change on a touched file ----
rc, out = run("copy", "job5", "--source", R)
C5 = os.path.join(STATE, "copies", "job5", "repo")
write(os.path.join(C5, "keep.txt"), "keep job5\n")
write(os.path.join(R, "keep.txt"), "keep local edit\n")
rc, out = run("merge-copies", "job5", "--target", R, "--no-test")
ok(rc == 1 and "unstaged changes in keep.txt" in out, "an unstaged target change on a touched file stops with a clear message", out)
git(R, "checkout", "-q", "--", "keep.txt")

# ---- failing tests, then --force after the copy changed ----
rc, out = run("merge-copies", "job5", "--target", R, "--test", " ".join('"%s"' % a for a in FAIL_CMD))
ok(rc == 1 and "tests: FAIL" in out and "| boom" in out and (registry()["job5"].get("merge") or {}).get("state") == "tests-failed", "failing tests stop the merge and show the log tail", out)
write(os.path.join(C5, "keep2.txt"), "more\n")
rc, out = run("merge-copies", "job5", "--target", R, "--no-test")
ok(rc == 1 and "changed since it was merged" in out and "--force" in out, "a changed copy is not applied twice without --force")
git(R, "reset", "-q", "--hard")
rc, out = run("merge-copies", "job5", "--target", R, "--no-test", "--force")
ok(rc == 0 and read(os.path.join(R, "keep2.txt")) == "more\n", "--force applies the current changes")
commit_all(R, "job5")

# ---- new on both sides, deleted in the target ----
C7, C8 = (os.path.join(STATE, "copies", j, "repo") for j in ("job7", "job8"))
write(os.path.join(C7, "keep.txt"), "keep job7\n")
write(os.path.join(C8, "README2.md"), "copy\n")
write(os.path.join(R, "README2.md"), "target\n")
git(R, "rm", "-q", "keep.txt")
before = git(R, "status", "--porcelain")
rc, out = run("merge-copies", "job7", "job8", "--target", R, "--dry-run")
ok(rc == 1 and "deleted in the target" in out and "already exists in the target" in out and "2 of 2 copies would not apply" in out,
   "dry run checks every copy and reports both problems", out)
ok(git(R, "status", "--porcelain") == before, "dry run writes nothing into the target")
rc, out = run("merge-copies", "job7", "job8", "--target", R, "--no-test")
ok(rc == 1 and "keep.txt was changed in the copy but deleted in the target" in out, "a change to a file the target deleted stops the merge")
git(R, "reset", "-q", "--hard")
os.remove(os.path.join(R, "README2.md"))

# ---- renamed on both sides (same name), config test command + dir, --test-end, unregistered clone ----
write(os.path.join(R, "notes.txt"), LINES)
commit_all(R, "notes")
cfg = os.path.join(P, "session-master-kit", "session-master-config.json")
write(cfg, json.dumps({"copies": {"dir": os.path.join(T, "cfgcopies", "{job}"), "test": PASS_CMD}}))
rc, out = run("copy", "job9", "--source", R)
C9 = os.path.join(T, "cfgcopies", "job9")
ok(rc == 0 and os.path.isdir(os.path.join(C9, ".git")), "config copies.dir places the copy", out)
os.rename(os.path.join(C9, "notes.txt"), os.path.join(C9, "notes2.txt"))
write(os.path.join(C9, "notes2.txt"), LINES + "from job9\n")
git(R, "mv", "notes.txt", "notes2.txt")
commit_all(R, "rename notes")
CU = os.path.join(T, "cfgcopies", "jobu")
git(T, "clone", "-q", R, CU)
write(os.path.join(CU, "unreg.txt"), "u\n")
rc, out = run("merge-copies", "job9", "jobu", "--test-end")
ok(rc == 0 and "renamed to notes2.txt on both sides" in out and read(os.path.join(R, "notes2.txt")) == LINES + "from job9\n", "same rename on both sides becomes a change of the new name", out)
ok(out.count("tests: PASS") == 1 and os.path.isfile(os.path.join(R, "unreg.txt")), "--test-end runs the config test once; the unregistered clone is found and merged")
ok((registry().get("jobu") or {}).get("base"), "an unregistered clone is registered when merged")

# ---- CRLF file with a lone CR, renamed in the target: bytes stay exact ----
commit_all(R, "job9 + unregistered")
WIN = b"one\r\ntwo\r\nthree\rstill three\r\nfour\r\n"
write(os.path.join(R, "win.txt"), WIN)
commit_all(R, "win")
run("copy", "job10", "--source", R)
write(os.path.join(T, "cfgcopies", "job10", "win.txt"), WIN.replace(b"two", b"TWO"))
os.makedirs(os.path.join(R, "w"))
git(R, "mv", "win.txt", "w/win.txt")
rc, out = run("merge-copies", "job10", "--no-test")
ok(rc == 0 and open(os.path.join(R, "w", "win.txt"), "rb").read() == WIN.replace(b"two", b"TWO"), "CRLF and lone-CR content survives the rename-following rewrite", out)

# ---- compact output, --keep-both (add/add hunks), summary run of tests/test-kit.sh ----
CNT_CMD = [sys.executable, "-c", "print('7 PASS, 0 FAIL')"]
commit_all(R, "job10")
write(os.path.join(R, "cmds.txt"), "a\nb\nc\n")
write(os.path.join(R, "one.txt"), "x = a, b\n")
write(os.path.join(R, "m.txt"), "".join(l + "\n" for l in "abcdefghij"))
commit_all(R, "lists")
for j in ("k1", "k2", "k3", "k4", "k6", "k7"):
	run_raw("copy", j, "--source", R)
CK = dict((j, os.path.join(T, "cfgcopies", j)) for j in ("k1", "k2", "k3", "k4", "k6", "k7"))
write(os.path.join(CK["k1"], "cmds.txt"), "a\nb\nk1cmd\nc\n")
write(os.path.join(CK["k2"], "cmds.txt"), "a\nb\nk2cmd\nc\n")
rc, out = run_raw("merge-copies", "k1", "--target", R, "--test", " ".join('"%s"' % a for a in CNT_CMD))
ok(rc == 0 and "k1: applied 1 file(s) +1 -0, tests PASS (7 PASS, 0 FAIL)" in out, "compact output: one summary line per copy with the test counts", out)
ok("(base" not in out and "tests: PASS" not in out and len(out.strip().splitlines()) <= 3, "compact output has no header, rename notes or test command line", out)
rc, out = run_raw("merge-copies", "k1", "--target", R, "--verbose", "--force", "--no-test")
ok(rc == 0 and "(base" in out and "applied to " in out, "--verbose adds the detail lines", out)
git(R, "reset", "-q", "--hard")
rc, out = run_raw("merge-copies", "k1", "--target", R, "--no-test", "--force")
commit_all(R, "k1")
rc, out = run_raw("merge-copies", "k2", "--target", R, "--no-test")
ok(rc == 1 and "STOPPED" in out and "cmds.txt (1 hunk)" in out, "without --keep-both an add/add conflict stops, hunk count named", out)
git(R, "reset", "-q", "--hard")
rc, out = run_raw("merge-copies", "k2", "--target", R, "--no-test", "--force", "--keep-both")
ok(rc == 0 and "keep-both: cmds.txt hunk 1" in out and "k2: applied 1 file(s)" in out and "1 hunk(s) kept both" in out,
   "--keep-both resolves add/add entries on separate lines and reports the hunk", out)
ok(read(os.path.join(R, "cmds.txt")) == "a\nb\nk1cmd\nk2cmd\nc\n" and "<<<<" not in read(os.path.join(R, "cmds.txt")), "ours first, then theirs, no markers")
ok(git(R, "diff", "--name-only", "--diff-filter=U") == "" and "cmds.txt" in git(R, "diff", "--cached", "--name-only"), "the resolved file is staged again, nothing unmerged")
commit_all(R, "k2")
# the same list entries edited on ONE line are an edit/edit conflict: still stops, markers stay
write(os.path.join(CK["k3"], "one.txt"), "x = a, b, k3\n")
write(os.path.join(CK["k4"], "one.txt"), "x = a, b, k4\n")
run_raw("merge-copies", "k3", "--target", R, "--no-test")
commit_all(R, "k3")
rc, out = run_raw("merge-copies", "k4", "--target", R, "--no-test", "--keep-both")
ok(rc == 1 and "one.txt (1 hunk)" in out and "keep-both:" not in out and "<<<<<<<" in read(os.path.join(R, "one.txt")), "entries edited on one line stay a real conflict", out)
git(R, "reset", "-q", "--hard")
# a file with one add/add hunk and one real conflict: the first is resolved, the second stops the merge
write(os.path.join(CK["k6"], "m.txt"), "a\nb\nc\nk6x\nd\ne\nf\ng\nh\ni6\nj\n")
write(os.path.join(CK["k7"], "m.txt"), "a\nb\nc\nk7x\nd\ne\nf\ng\nh\ni7\nj\n")
run_raw("merge-copies", "k6", "--target", R, "--no-test")
commit_all(R, "k6")
rc, out = run_raw("merge-copies", "k7", "--target", R, "--no-test", "--keep-both")
txt = read(os.path.join(R, "m.txt"))
ok(rc == 1 and "keep-both: m.txt hunk 1" in out and "m.txt (1 hunk)" in out and "1 add/add hunk(s) kept both" in out, "mixed file: add/add resolved, edit/edit reported with its hunk count", out)
ok("k6x\nk7x\n" in txt and txt.count("<<<<<<<") == 1 and "i6" in txt and "i7" in txt, "mixed file content: both entries kept, one marker pair left")
git(R, "reset", "-q", "--hard")
# summary-only test run of tests/test-kit.sh after the last copy (no --test, no config test command)
if os.name != "nt":
	write(os.path.join(R, "tests", "test-kit.sh"), "echo '5 PASS, 0 FAIL'\n")
	commit_all(R, "test script")
	write(cfg, json.dumps({"copies": {"dir": os.path.join(T, "cfgcopies", "{job}")}}))
	run_raw("copy", "k8", "--source", R)
	write(os.path.join(T, "cfgcopies", "k8", "keep.txt"), "keep k8\n")
	rc, out = run_raw("merge-copies", "k8", "--target", R)
	ok(rc == 0 and "tests after the last copy: PASS (5 PASS, 0 FAIL)" in out, "tests/test-kit.sh --summary runs once after the last copy", out)

# ---- procs shows the copy, usage errors, help ----
run("agent-add", "--from", "tester", "job1", "worker", "--status", "docs/agent-status/job1.md")
rc, out = run("procs")
ok("    copy: " + C1 in out, "procs shows the copy folder of a registered agent", out)
rc, out = run("merge-copies")
ok(rc == 2 and "usage: master.py merge-copies" in out, "merge-copies without JOB prints the usage")
rc, out = run("merge-copies", "job1", "job1")
ok(rc == 2 and "listed twice" in out, "a job listed twice is refused")
rc, out = run("merge-copies", "job1", "--test", "x", "--no-test")
ok(rc == 2, "--test with --no-test is refused")
rc, out = run("merge-copies", "nojob", "--target", R)
ok(rc == 1 and "no copy for nojob" in out, "an unknown job stops with a clear message")
rc, out = run("help", "merge-copies")
ok(rc == 0 and "merge-copies JOB..." in out, "help merge-copies")

shutil.rmtree(T, ignore_errors=True)
print("ALL PASS" if not fails else "%d FAILED" % fails)
sys.exit(1 if fails else 0)
