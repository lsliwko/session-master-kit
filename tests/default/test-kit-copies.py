#!/usr/bin/env python3
"""Parallel working copies tests (any OS, Python 3.12+, stdlib only, no git): `copy` (registry, manifest, idempotent, config folder,
ignore list, refused destinations, too little disk space), `copies`, `merge-copies` (new/changed/deleted/binary files, 3-way merge of both-changed files
without a commit, overlapping conflicts with resume after the resolution, skip when already applied, files new on both sides, files
deleted in the target or in the copy, binary files changed on both sides, failing tests, --force, --dry-run, --test-end, config
test command, compact output, --keep-both, test-kit.sh summary run), `procs` showing the copy folder and usage errors.
Usage: python3 test-kit-copies.py KIT_PROJECT_ROOT"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kitcopies-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
PASS_CMD = [sys.executable, "-c", "import sys; sys.exit(0)"]
FAIL_CMD = [sys.executable, "-c", "import sys; print('boom'); sys.exit(3)"]


ok = tkit.ok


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
	           SESSION_MASTER_KIT_LEDGER_OK="1", PYTHONIOENCODING="utf-8")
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
	                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ENV, cwd=P, timeout=1500)
	return r.returncode, r.stdout.decode("utf-8", "replace")


def write(path, text, mode="w"):
	"""Write TEXT (str or bytes) to PATH, creating folders."""
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, mode + ("b" if isinstance(text, bytes) else "")) as f:
		f.write(text)


read = tkit.read


def readb(path):
	"""Return the bytes of PATH."""
	with open(path, "rb") as f:
		return f.read()


def registry():
	"""Return the copies registry of the isolated state dir."""
	with open(os.path.join(STATE, "copies.json"), encoding="utf-8") as f:
		return json.load(f)


def tree(root):
	"""Return {relative path: bytes} of every file under ROOT."""
	out = {}
	for dp, dn, fn in os.walk(root):
		for n in fn:
			p = os.path.join(dp, n)
			out[os.path.relpath(p, root).replace(os.sep, "/")] = readb(p)
	return out


LINES = "".join("line %d\n" % i for i in range(1, 21))
R = os.path.join(T, "target")
write(os.path.join(R, "lib", "a.py"), LINES)
write(os.path.join(R, "lib", "b.py"), "b1\nb2\nb3\n")
write(os.path.join(R, "docs", "x.md"), "# x\n")
write(os.path.join(R, "keep.txt"), "keep\n")
write(os.path.join(R, ".git", "HEAD"), "ref: refs/heads/main\n")
write(os.path.join(R, "old.log"), "ignored at copy time\n")
caches = ("session-master-kit/.state/session-project-cache.json", ".state/pycache/x", "lib/__pycache__/x", "lib/x.pyc", "lib/y.pyo")
for cache in caches:
	write(os.path.join(R, cache), "target\n")
cfg = os.path.join(P, "session-master-kit", "session-master-config.json")
write(cfg, json.dumps({"copies": {"dir": os.path.join(STATE, "copies", "{job}", "repo"), "ignore": ["*.log"]}}))

# ---- copy / copies ----
rc, out = run("copy", "job1", "--source", R)
C1 = os.path.join(STATE, "copies", "job1", "repo")
ok(rc == 0 and "copy: " + C1 in out and os.path.isfile(os.path.join(C1, "lib", "a.py")), "copy JOB copies the source into <state>/copies/JOB/repo", out)
ok(not os.path.exists(os.path.join(C1, ".git")) and not os.path.exists(os.path.join(C1, "old.log")), "the ignore list (.git, config *.log) is left out of the copy")
ok(all(not os.path.exists(os.path.join(C1, cache)) for cache in caches), "state and bytecode are excluded from copies")
e = registry().get("job1") or {}
ok(e.get("base") and os.path.realpath(e.get("source")) == os.path.realpath(R) and e.get("path") == C1 and e.get("files") == 4, "registry records path, source, base id and file count")
ok(os.path.isfile(os.path.join(STATE, "copies", "base", "job1.json")) and os.path.isfile(os.path.join(STATE, "copies", "base", "job1.zip")), "base manifest and text archive are kept in <state>/copies/base/")
rc, out = run("copy", "job1", "--source", R)
ok(rc == 0 and out.startswith("exists: ") and e["base"][:7] in out, "copy JOB again reports the existing copy")
C2 = os.path.join(T, "custom", "job2")
rc, out = run("copy", "job2", "--source", R, "--dest", C2)
ok(rc == 0 and read(os.path.join(C2, "keep.txt")) == "keep\n", "copy --dest puts the copy there")
for j in ("job3", "job4", "job7", "job8", "job11"):
	run("copy", j, "--source", R)
rc, out = run("copy", "bad/name")
ok(rc == 2, "copy refuses a job name with a slash")
rc, out = run("copy", "jobz", "--source", os.path.join(T, "nonexistent"))
ok(rc == 1 and "not a folder" in out, "copy refuses a source that is not a folder")
os.makedirs(os.path.join(T, "occupied"))
rc, out = run("copy", "jobo", "--source", R, "--dest", os.path.join(T, "occupied"))
ok(rc == 1 and "not the registered copy" in out, "copy refuses an existing folder that is not its registered copy")
SMALL = ("import collections, os, runpy, shutil, sys\n"
         "sys.path.insert(0, os.path.dirname(sys.argv[1]))\nimport platform_compat\n"
         "platform_compat.clone_file = lambda src, dst: False\n"
         "sys.modules['smk_platform_compat'] = platform_compat\n"
         "shutil.disk_usage = lambda path: collections.namedtuple('U', 'total used free')(100, 90, 10)\n"
         "sys.argv = sys.argv[1:]\nrunpy.run_path(sys.argv[0], run_name='__main__')\n")
r = subprocess.run([sys.executable, "-I", "-c", SMALL, os.path.join(P, "session-master-kit", "master.py"), "copy", "jobbig", "--source", R],
                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=ENV, cwd=P, timeout=1500)
out = r.stdout.decode("utf-8", "replace")
ok(r.returncode == 1 and "more than half" in out and not os.path.exists(os.path.join(STATE, "copies", "jobbig", "repo")) and "jobbig" not in registry(),
   "copy refuses a source larger than half of the free disk space and leaves nothing behind", out)
rc, out = run("copies")
ok(rc == 0 and all(j + ": " in out for j in ("job1", "job2", "job3", "job4")) and "0 changed path(s)" in out, "copies lists the registered copies", out)

# ---- job1: changed, new, binary, ignored files ----
write(os.path.join(C1, "lib", "a.py"), LINES.replace("line 2\n", "line 2 job1\n"))
write(os.path.join(C1, "lib", "new1.py"), "new1\n")
write(os.path.join(C1, "img.bin"), bytes(range(256)) * 4)
for cache in caches:
	write(os.path.join(C1, cache), "copy\n")
write(os.path.join(C1, "debug.log"), "ignored\n")
write(os.path.join(C1, ".git", "x"), "ignored\n")
write(os.path.join(C1, "docs", "agent-status", "job1.md"), "- step\n")
rc, out = run("merge-copies", "job1", "--target", R, "--test", " ".join('"%s"' % a for a in PASS_CMD))
ok(rc == 0 and "tests: PASS" in out and "nothing committed" in out and "3 file(s)" in out, "merge-copies applies job1 and runs the tests", out)
ok(os.path.isfile(os.path.join(R, "lib", "new1.py")) and "line 2 job1" in read(os.path.join(R, "lib", "a.py")), "changed and new files arrive in the target")
ok(all(read(os.path.join(R, cache)) == "target\n" for cache in caches), "merge leaves target state and bytecode untouched")
ok(not os.path.exists(os.path.join(R, "debug.log")) and not os.path.exists(os.path.join(R, ".git", "x")), "ignored files of the copy are not merged")
ok(not os.path.exists(os.path.join(R, "docs", "agent-status")), "agent status files written inside the copy are not merged")
ok(readb(os.path.join(R, "img.bin")) == bytes(range(256)) * 4, "binary file arrives byte-exact")
ok((registry()["job1"].get("merge") or {}).get("state") == "applied", "registry records the applied merge")
rc, out = run("merge-copies", "job1", "--target", R, "--no-test")
ok(rc == 0 and "already applied" in out, "a rerun skips an already applied copy")

# ---- job2: both sides changed a.py in different places (3-way merge), new file, deleted file, edited file ----
write(os.path.join(C2, "lib", "a.py"), LINES.replace("line 15\n", "line 15 job2\n"))
write(os.path.join(C2, "lib", "c.py"), "c\n")
write(os.path.join(C2, "lib", "b.py"), "b1\nb2 job2\nb3\n")
os.remove(os.path.join(C2, "docs", "x.md"))
rc, out = run("merge-copies", "job2", "--target", R, "--no-test")
ok(rc == 0 and "4 file(s)" in out, "job2 merges", out)
a_txt = read(os.path.join(R, "lib", "a.py"))
ok("line 15 job2" in a_txt and "line 2 job1" in a_txt and "<<<<" not in a_txt, "non-overlapping changes of both sides merge in one file")
ok(read(os.path.join(R, "lib", "b.py")) == "b1\nb2 job2\nb3\n" and os.path.isfile(os.path.join(R, "lib", "c.py")), "a file changed only in the copy and a new file arrive")
ok(not os.path.exists(os.path.join(R, "docs", "x.md")) and not os.path.exists(os.path.join(R, "docs")), "deletion applied, emptied folder removed")

# ---- job3 conflicts with job1 on line 2; stop, rerun before and after the resolution ----
C3 = os.path.join(STATE, "copies", "job3", "repo")
write(os.path.join(C3, "lib", "a.py"), LINES.replace("line 2\n", "line 2 job3\n"))
rc, out = run("merge-copies", "job3", "job4", "--target", R, "--no-test")
ok(rc == 1 and "STOPPED" in out and "WITH CONFLICTS in lib/a.py (1 hunk)" in out and "job4" not in out.split("STOPPED")[1], "an overlapping change stops the merge with the file and hunk count named", out)
conf = read(os.path.join(R, "lib", "a.py"))
ok("<<<<<<< ours\nline 2 job1\n=======\nline 2 job3\n>>>>>>> theirs\n" in conf and (registry()["job3"].get("merge") or {}).get("state") == "conflict", "conflict markers in the target; registry state conflict")
rc, out = run("merge-copies", "job3", "job4", "--target", R, "--no-test")
ok(rc == 1 and "still unresolved" in out, "rerun before the resolution refuses")
write(os.path.join(R, "lib", "a.py"), LINES.replace("line 2\n", "line 2 job1 job3\n").replace("line 15\n", "line 15 job2\n"))
rc, out = run("merge-copies", "job3", "job4", "--target", R, "--test", " ".join('"%s"' % a for a in PASS_CMD))
ok(rc == 0 and "had conflicts earlier, now resolved" in out and "job4: no changes" in out and "tests: PASS" in out, "rerun after the resolution resumes, tests the resolution, skips an unchanged copy", out)

# ---- failing tests, then --force after the copy changed ----
rc, out = run("copy", "job5", "--source", R)
C5 = os.path.join(STATE, "copies", "job5", "repo")
write(os.path.join(C5, "keep.txt"), "keep job5\n")
rc, out = run("merge-copies", "job5", "--target", R, "--test", " ".join('"%s"' % a for a in FAIL_CMD))
ok(rc == 1 and "tests: FAIL" in out and "| boom" in out and (registry()["job5"].get("merge") or {}).get("state") == "tests-failed", "failing tests stop the merge and show the log tail", out)
write(os.path.join(C5, "keep2.txt"), "more\n")
rc, out = run("merge-copies", "job5", "--target", R, "--no-test")
ok(rc == 1 and "changed since it was merged" in out and "--force" in out, "a changed copy is not applied twice without --force")
rc, out = run("merge-copies", "job5", "--target", R, "--no-test", "--force")
ok(rc == 0 and read(os.path.join(R, "keep2.txt")) == "more\n" and read(os.path.join(R, "keep.txt")) == "keep job5\n", "--force applies the current changes")

# ---- new on both sides, deleted in the target, deleted in the copy but changed in the target, binary on both sides ----
C7, C8, C11, C12 = (os.path.join(STATE, "copies", j, "repo") for j in ("job7", "job8", "job11", "job12"))
write(os.path.join(C7, "keep.txt"), "keep job7\n")
write(os.path.join(C8, "README2.md"), "copy\n")
write(os.path.join(R, "README2.md"), "target\n")
os.remove(os.path.join(R, "keep.txt"))
before = tree(R)
rc, out = run("merge-copies", "job7", "job8", "--target", R, "--dry-run")
ok(rc == 1 and "deleted in the target" in out and "already exists in the target" in out and "2 of 2 copies would not apply" in out,
   "dry run checks every copy and reports both problems", out)
ok(tree(R) == before, "dry run writes nothing into the target")
rc, out = run("merge-copies", "job7", "job8", "--target", R, "--no-test")
ok(rc == 1 and "keep.txt was changed in the copy but deleted in the target" in out and tree(R) == before, "a change to a file the target deleted stops the merge, nothing written", out)
write(os.path.join(R, "keep.txt"), "keep job5\n")
os.remove(os.path.join(R, "README2.md"))
os.remove(os.path.join(C11, "lib", "b.py"))
write(os.path.join(R, "lib", "b.py"), "b1\nb2 target\nb3\n")
rc, out = run("merge-copies", "job11", "--target", R, "--no-test")
ok(rc == 1 and "lib/b.py was deleted in the copy but changed in the target" in out, "a file deleted in the copy but changed in the target stops the merge", out)
write(os.path.join(R, "lib", "b.py"), "b1\nb2 job2\nb3\n")
run("copy", "job12", "--source", R)
write(os.path.join(R, "img.bin"), bytes(range(255, -1, -1)) * 4)
write(os.path.join(C12, "img.bin"), bytes(range(256)) * 4 + b"x")
rc, out = run("merge-copies", "job12", "--target", R, "--no-test")
ok(rc == 1 and "img.bin changed on both sides and cannot be merged line by line" in out, "a binary file changed on both sides stops the merge", out)

# ---- config test command + dir, --test-end, CRLF and lone CR in a both-changed file ----
write(cfg, json.dumps({"copies": {"dir": os.path.join(T, "cfgcopies", "{job}"), "test": PASS_CMD, "ignore": ["*.log"]}}))
WIN = b"one\r\ntwo\r\nthree\rstill three\r\nfour\r\nfive\r\n"
write(os.path.join(R, "win.txt"), WIN)
rc, out = run("copy", "job9", "--source", R)
C9 = os.path.join(T, "cfgcopies", "job9")
ok(rc == 0 and os.path.isfile(os.path.join(C9, "win.txt")), "config copies.dir places the copy", out)
write(os.path.join(C9, "win.txt"), WIN.replace(b"two", b"TWO"))
write(os.path.join(R, "win.txt"), WIN.replace(b"five", b"FIVE"))
rc, out = run("merge-copies", "job9", "--test-end")
ok(rc == 0 and readb(os.path.join(R, "win.txt")) == WIN.replace(b"two", b"TWO").replace(b"five", b"FIVE"), "CRLF and lone-CR content survives a 3-way merge byte-exact", out)
ok(out.count("tests: PASS") == 1, "--test-end runs the config test once", out)

# ---- compact output, --keep-both (add/add hunks) ----
CNT_CMD = [sys.executable, "-c", "print('7 PASS, 0 FAIL')"]
write(os.path.join(R, "cmds.txt"), "a\nb\nc\n")
write(os.path.join(R, "one.txt"), "x = a, b\n")
write(os.path.join(R, "m.txt"), "".join(l + "\n" for l in "abcdefghij"))
for j in ("k1", "k2", "k3", "k4", "k6", "k7"):
	run_raw("copy", j, "--source", R)
CK = dict((j, os.path.join(T, "cfgcopies", j)) for j in ("k1", "k2", "k3", "k4", "k6", "k7"))
write(os.path.join(CK["k1"], "cmds.txt"), "a\nb\nk1cmd\nc\n")
write(os.path.join(CK["k2"], "cmds.txt"), "a\nb\nk2cmd\nc\n")
rc, out = run_raw("merge-copies", "k1", "--target", R, "--test", " ".join('"%s"' % a for a in CNT_CMD))
ok(rc == 0 and "k1: applied 1 file(s) +1 -0, tests PASS (7 PASS, 0 FAIL)" in out, "compact output: one summary line per copy with the test counts", out)
ok("(base" not in out and "tests: PASS" not in out and len(out.strip().splitlines()) <= 3, "compact output has no header or test command line", out)
rc, out = run_raw("merge-copies", "k1", "--target", R, "--verbose", "--force", "--no-test")
ok(rc == 0 and "(base" in out and "applied to " in out, "--verbose adds the detail lines", out)
rc, out = run_raw("merge-copies", "k2", "--target", R, "--no-test")
ok(rc == 1 and "STOPPED" in out and "cmds.txt (1 hunk)" in out, "without --keep-both an add/add conflict stops, hunk count named", out)
write(os.path.join(R, "cmds.txt"), "a\nb\nk1cmd\nc\n")
rc, out = run_raw("merge-copies", "k2", "--target", R, "--no-test", "--force", "--keep-both")
ok(rc == 0 and "keep-both: cmds.txt hunk 1" in out and "k2: applied 1 file(s)" in out and "1 hunk(s) kept both" in out,
   "--keep-both resolves add/add entries on separate lines and reports the hunk", out)
ok(read(os.path.join(R, "cmds.txt")) == "a\nb\nk1cmd\nk2cmd\nc\n", "ours first, then theirs, no markers")
# a word replaced by one side is an edit/edit conflict: still stops, markers stay (inserted words: test-kit-copies-refresh.py)
write(os.path.join(CK["k3"], "one.txt"), "x = a, k3\n")
write(os.path.join(CK["k4"], "one.txt"), "x = a, b, k4\n")
run_raw("merge-copies", "k3", "--target", R, "--no-test")
rc, out = run_raw("merge-copies", "k4", "--target", R, "--no-test", "--keep-both")
ok(rc == 1 and "one.txt (1 hunk)" in out and "keep-both:" not in out and "<<<<<<<" in read(os.path.join(R, "one.txt")), "a replaced word on one line stays a real conflict", out)
write(os.path.join(R, "one.txt"), "x = a, b\n")
# a file with one add/add hunk and one real conflict: the first is resolved, the second stops the merge
write(os.path.join(CK["k6"], "m.txt"), "a\nb\nc\nk6x\nd\ne\nf\ng\nh\ni6\nj\n")
write(os.path.join(CK["k7"], "m.txt"), "a\nb\nc\nk7x\nd\ne\nf\ng\nh\ni7\nj\n")
run_raw("merge-copies", "k6", "--target", R, "--no-test")
rc, out = run_raw("merge-copies", "k7", "--target", R, "--no-test", "--keep-both")
txt = read(os.path.join(R, "m.txt"))
ok(rc == 1 and "keep-both: m.txt hunk 1" in out and "m.txt (1 hunk)" in out and "1 add/add hunk(s) kept both" in out, "mixed file: add/add resolved, edit/edit reported with its hunk count", out)
ok("k6x\nk7x\n" in txt and txt.count("<<<<<<<") == 1 and "i6" in txt and "i7" in txt, "mixed file content: both entries kept, one marker pair left")
# summary-only test run of tests/test-kit.sh after the last copy (no --test, no config test command)
if os.name != "nt" and shutil.which("bash"):
	write(os.path.join(R, "tests", "test-kit.sh"), "echo '5 PASS, 0 FAIL'\n")
	write(cfg, json.dumps({"copies": {"dir": os.path.join(T, "cfgcopies", "{job}")}}))
	run_raw("copy", "k8", "--source", R)
	write(os.path.join(T, "cfgcopies", "k8", "keep.txt"), "keep k8\n")
	rc, out = run_raw("merge-copies", "k8", "--target", R)
	ok(rc == 0 and "tests after the last copy: PASS (5 PASS, 0 FAIL)" in out, "tests/test-kit.sh --summary runs once after the last copy", out)

# ---- procs shows the copy, usage errors, help, no git or bash in the module ----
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
src_text = tkit.kit_text("smk/copies/copies.py", root=P)
ok('"git"' not in src_text and '"bash"' in src_text and 'shutil.which("bash")' in src_text, "copies.py has no git call and uses bash only behind shutil.which")

shutil.rmtree(T, ignore_errors=True)
print("ALL PASS" if not tkit.failures() else "%d FAILED" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
