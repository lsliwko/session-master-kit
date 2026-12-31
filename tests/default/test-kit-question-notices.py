#!/usr/bin/env python3
"""Messages a question gets when a linked task is completed (any OS, stdlib only): every link record, once per task, question and
result, states that stay, releases, replaced tasks, --quiet-questions, --note, --task, the promise warning, q-promises and two
processes at once. The commands run in this process (loaded once); two processes are real only where two must run at once.
Usage: python3 test-kit-question-notices.py KIT_PROJECT_ROOT"""
import atexit
import contextlib
import functools
import importlib.util
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kitqnote-")
atexit.register(shutil.rmtree, T, True)
atexit.register(os.chdir, os.path.dirname(T))	# runs first: Windows removes no current folder
ok = tkit.ok

HOME, STATE, P, D = (os.path.join(T, x) for x in ("home", "state", "proj", "docs"))
for d in (HOME, STATE, D):
	os.makedirs(d)
shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
os.makedirs(os.path.join(P, ".claude"), exist_ok=True)
QF, TF, LEDGER = os.path.join(D, "q.md"), os.path.join(D, "t.md"), os.path.join(D, "ledger.jsonl")
open(QF, "w").write("# Open questions\n\n## Open\n\n## Answered\n\n")
open(TF, "w").write("# Open tasks\n\n## Open\n\n## Done\n\n")
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=P, SESSION_MASTER_PROJECT_DIR=P, CLAUDE_MASTER_DIR=STATE, SESSION_MASTER_DIR=STATE,
           CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_SELF_TEST="1",
           MASTER_QUESTIONS_FILE=QF, MASTER_TASKS_FILE=TF, MASTER_LEDGER_FILE=LEDGER, SESSION_MASTER_KIT_LEDGER_OK="1",
           SESSION_MASTER_PROVIDER="claude", AGY_BIN="none", SMK_QUOTA_CACHE_ONLY="1", PYTHONIOENCODING="utf-8",
           HOME=HOME, USERPROFILE=HOME, CODEX_HOME=os.path.join(HOME, ".codex"))
for _k in ("MASTER_TASK_PROJECT", "CLAUDE_RAG_DIR"):
	ENV.pop(_k, None)
MASTER = os.path.join(P, "session-master-kit", "master.py")


def start(*args):
	return subprocess.Popen([sys.executable, "-I", MASTER, *map(str, args)], env=ENV, cwd=P, stdout=subprocess.PIPE,
	                        stderr=subprocess.STDOUT, text=True, encoding="utf-8")


def load_master():
	os.environ.clear()
	os.environ.update(ENV)
	os.chdir(P)
	sys.path.insert(0, os.path.dirname(MASTER))
	spec = importlib.util.spec_from_file_location("master", MASTER)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	from smk.base import platform_compat	# `ps` once per process: the sessions of this machine are no subject here
	platform_compat._rows_ps = functools.lru_cache(maxsize=None)(platform_compat._rows_ps)
	return module


KIT_MASTER = None


def run(*args, code=0):
	global KIT_MASTER
	KIT_MASTER = KIT_MASTER or load_master()
	buf, argv, rc = io.StringIO(), sys.argv, 0
	sys.argv = [MASTER, *map(str, args)]
	try:
		with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
			try:
				KIT_MASTER._run()
			except SystemExit as ex:
				rc = ex.code if isinstance(ex.code, int) else 0 if ex.code is None else 1
				if not isinstance(ex.code, (int, type(None))):
					print(ex.code)
	finally:
		sys.argv = argv
	out = buf.getvalue()
	ok(rc == code if code is not None else True, "%s -> %s: %s" % (args, rc, out))
	return out


def unread(q):
	from smk.ledger import chat
	return chat.question_snapshot()[3][q]["read"] is False


def number(out, letter):
	return int(re.search(r"\b%s(\d+)" % letter, out).group(1))


def task(title, text="Do it.", *extra):
	return number(run("t-add", "--title", title, *extra, text), "T")


def question(title, *extra):
	return number(run("q-add", "--title", title, *extra, "Question %s? (a) yes (b) no" % title), "Q")


def facts(q=None, event="notice"):
	return [e for e in lf.facts(LEDGER) if e["kind"] == "q" and e["event"] == event and (q is None or str(e["id"]) == str(q))]


def turn(q):
	return lf.values(LEDGER)["Q%d" % q].get("turn")


def texts(q):
	return [e["text"] for e in facts(q)]


run("ledger-import")

# the only link is the task recorded with the answer
q_ans = question("answer link")
t_ans = task("skills", "Plan: the question.")
run("t-block", t_ans, "--on", "Q%d" % q_ans)
run("q-answer", q_ans, "a")
run("q-reply", q_ans, "Thank you. I write here when it is in the game.")
run("t-done", t_ans, "In the game.")
ok(len(texts(q_ans)) == 1 and turn(q_ans) == "answered", "answer link: %s %s" % (texts(q_ans), turn(q_ans)))

# every link record; the turn stays; unread
q_task = question("linked by q-add")
t1 = task("first work", "Do it.", "--question", q_task)
q_blocks = question("linked by blocks", "--blocks", t1)
q_link = question("linked by t-link")
run("t-link", t1, "--q", q_link)
q_wait = question("linked by a wait")
run("t-block", t1, "--on", "Q%d" % q_wait)
before = {q: turn(q) for q in (q_task, q_blocks, q_link, q_wait)}
out = run("t-done", t1, "Numbers are 4 and 5.")
for q in before:
	ok(len(texts(q)) == 1, "one message in Q%d: %s %s" % (q, texts(q), out))
	body = texts(q)[0]
	ok('T%d "first work": completed.' % t1 in body and "Numbers are 4 and 5." in body and "not mean released" in body, body)
	ok(turn(q) == before[q] == "author", "the open choice stays open: %s" % turn(q))
shown = run("q-show", q_task)
ok("Numbers are 4 and 5." in shown, shown)

# answered and closed questions keep their state, and are unread
q_answered = question("answered one")
t2 = task("second work", "Do it.", "--question", q_answered)
run("q-answer", q_answered, "a")
q_closed = question("closed one")
run("t-link", t2, "--q", q_closed)
run("q-done", q_closed, "not needed")
before = (turn(q_answered), turn(q_closed))
run("t-done", t2, "Version 9.8.7 built, not installed yet.")
ok((turn(q_answered), turn(q_closed)) == before and before[1] == "closed", "states stay: %s" % (before,))
ok("names version 9.8.7" in texts(q_closed)[0] and "not installed yet" in texts(q_closed)[0], texts(q_closed)[0])
ok(q_closed not in [int(x) for x in re.findall(r"(?m)^Q(\d+) \[", run("q-list", "--master"))], "not waiting for the master")
last = facts(q_closed)[-1]
reads = [e for e in facts(q_closed, "read")]
ok(not reads or reads[-1].get("master_revision") != last.get("revision"), "unread")

# once per task, question and result; a reopen with another result tells again
run("t-done", t2, "Version 9.8.7 built, not installed yet.", code=None)
run("t-reopen", t2)
run("t-done", t2, "Version 9.8.7 built, not installed yet.")
ok(len(texts(q_closed)) == 1, "same result, one message: %s" % texts(q_closed))
run("t-reopen", t2)
run("t-done", t2, "Now installed.")
ok(len(texts(q_closed)) == 2, "new result, new message")

# several tasks in one call; a release after pre-release adds nothing
q_many = question("many")
t3, t4 = task("third"), task("fourth")
for t in (t3, t4):
	run("t-link", t, "--q", q_many)
run("t-done", "%d,%d" % (t3, t4), "Both done.")
ok(len(texts(q_many)) == 2, "one per task: %s" % texts(q_many))
q_rel = question("release")
t5 = task("fifth")
run("t-link", t5, "--q", q_rel)
run("t-prerelease", t5, "built")
ok(len(texts(q_rel)) == 1 and "waiting for a release" in texts(q_rel)[0] and "built" in texts(q_rel)[0], str(texts(q_rel)))
run("t-release", "--all-projects", t5, "shipped")
ok(len(texts(q_rel)) == 1, "release adds none: %s" % texts(q_rel))

# replaced and dropped tasks
q_super = question("super")
t6, t7 = task("old way"), task("new way")
run("t-link", t6, "--q", q_super)
run("t-done", t6, "Not needed.", "--superseded-by", t7)
ok('superseded by T%d "new way"' % t7 in texts(q_super)[0], str(texts(q_super)))

# quiet
q_quiet = question("quiet")
t8 = task("silent")
run("t-link", t8, "--q", q_quiet)
run("t-done", t8, "Done.", "--quiet-questions", "told in chat")
ok(not texts(q_quiet), "no message")
ok(any(e.get("quiet_questions") == "told in chat" for e in lf.facts(LEDGER)), "reason recorded")

# Q<n> in the task text: only without another link; quarters are no questions
q_free = question("free text")
t9 = task("free", "Asked in Q%d; the plan for Q1 2026 and Q1-Q3 stays, see x/Q%d and v%d.Q%d." % (q_free, q_task, 1, q_ans))
count_task, count_first = len(texts(q_task)), len(texts(q_ans))
run("t-done", t9, "Free text works.")
ok(len(texts(q_free)) == 1, "free text link")
ok(len(texts(q_task)) == count_task and len(texts(q_ans)) == count_first, "no false hits")

# --note: state unchanged, also on an answered question; --task links; promise warning
q_note = question("note")
run("q-answer", q_note, "a")
run("q-reply", q_note, "Fine.")
ok(turn(q_note) == "answered", turn(q_note))
run("q-reply", q_note, "A second reply is refused.", code=1)
run("q-reply", q_note, "--note", "Here is the number: 7.")
run("q-write", q_note, "--note", "And one more: 8.")
ok(turn(q_note) == "answered" and texts(q_note) == ["Here is the number: 7.", "And one more: 8."], str(texts(q_note)))
run("q-reply", q_note, "--note", "And one more: 8.", code=1)
run("q-reply", q_note, "--note", "--ask", "no", code=1)
out = run("q-reply", q_note, "--note", "I will update you here.")
ok("WARNING" in out and "t-link N --q %d" % q_note in out, out)
t10 = task("promised work")
out = run("q-reply", q_note, "--note", "--task", t10, "You get the result here.")
ok("WARNING" not in out and "linked" in out, out)
run("q-reply", q_note, "--note", "--task", 999999, "x", code=1)
ok("WARNING" not in run("q-reply", q_note, "--note", "The crash comes back after a restart."), "no promise")
q_write = question("write")
run("q-answer", q_write, "a")
out = run("q-write", q_write, "Started: the new build.")
ok("WARNING" in out, out)

# promise patterns: hits and misses
q_pat = question("patterns")
run("q-answer", q_pat, "a")
run("q-reply", q_pat, "Fine.")
for i, text in enumerate(("I'll write here when you can try it.", "I will keep this question updated.", "I report here when it is ready.",
                          "It comes with SMK 9.9.9.", "The demo is being built.", "This question comes back with three choices.",
                          "**Started: two jobs.**", "I will tell you here when it is installed.",
                          "Thank you. I write here when it is in the game.")):
	ok("WARNING" in run("q-reply", q_pat, "--note", text), "promise: " + text)
for text in ("The crash comes back after a restart, seen %d times.", "I will not ask again (%d).", "Nothing was started: %d.",
             "You got the result yesterday (%d).", "It was built and tested, %d files."):
	ok("WARNING" not in run("q-reply", q_pat, "--note", text % 1), "no promise: " + text)

# q-promises: the last master message announces and no open task will send it
q_p = question("promises")
t11 = task("promise work")
run("q-answer", q_p, "a")
run("q-reply", q_p, "--task", t11, "I will post the numbers.")
ok("Q%d " % q_p not in run("q-promises"), "an open task still sends it")
run("t-done", t11, "Numbers posted.", "--quiet-questions", "test")
out = run("q-promises")
ok("Q%d " % q_p in out and "Numbers posted." in out and "Q%d " % q_write in out and "no task linked" in out, out)
ok("Q%d " % q_note not in out, out)
ok("Q%d " % q_p not in run("q-promises", "--project", "otherproj"), "--project leaves out the questions of another project")

# a second finish of a reopened task sends its new result, also from a pre-release
q_again = question("again")
t15 = task("again work")
run("t-link", t15, "--q", q_again)
run("t-prerelease", t15, "build one")
run("t-resume", t15)
out = run("q-reply", q_again, "--note", "I will post the result.")
ok("WARNING" not in out, "a reopened task is open: " + out)
ok("Q%d " % q_again not in run("q-promises"), "a reopened task still sends it")
run("t-prerelease", t15, "build two")
ok(len(texts(q_again)) == 3 and "build two" in texts(q_again)[-1], str(texts(q_again)))

# the task ends between the saved text and the link: the result still arrives
q_late = question("late")
t16 = task("quick work")
run("t-done", t16, "Already there.")
out = run("q-write", q_late, "--note", "--task", t16, "I will post the numbers.")
ok(len(texts(q_late)) == 2 and "Already there." in texts(q_late)[-1] and "WARNING" not in out, "late result: %s %s" % (texts(q_late), out))

# promises without a linked task, also when the text names an open task
q_bare = question("bare")
t17 = task("unlinked work")
run("q-write", q_bare, "--note", "I will post more about T%d." % t17)
out = run("q-promises")
ok("Q%d " % q_bare in out and "no task linked" in out, out)

# a quarter is no question, also for the link a new task gets by itself
count = len(texts(q_ans))
ok(q_ans <= 4, "the first question has a quarter's number: %d" % q_ans)
t18 = task("Quarter", "Plan for Q%d 2027." % q_ans)
run("t-done", t18, "Planned.")
ok(len(texts(q_ans)) == count, "quarter: %s" % texts(q_ans))

# a notice never makes a newer question text look read
q_read = question("read")
t19 = task("read work")
run("t-link", t19, "--q", q_read)
run("t-done", t19, "Read me.")
run("q-read", q_read)
ok(not unread(q_read), "read after q-read")
run("q-write", q_read, "--replace", "New text? (a) go (b) stop")
ok(unread(q_read), "the replaced text is unread")

# an option is no value of another option; a missing reason writes nothing
t20 = task("kept open")
run("t-prerelease", t20, "built")
before_bytes = open(LEDGER, "rb").read()
for args in (("--quiet-questions", "--dry-run", t20), ("--quiet-questions", t20), ("--dry-run", "--quiet-questions"),
             ("--quiet-questions", "why", "--dry-run", t20)):
	run("t-release", "--all-projects", *args, code=None if "why" in args else 1)
	ok(open(LEDGER, "rb").read() == before_bytes, "nothing written: %s" % (args,))
run("t-done", t20, "x", "--note", "--auto-size", code=1)
run("t-done", t20, "x", "--quiet-questions", code=1)
ok(open(LEDGER, "rb").read() == before_bytes, "t-done wrote nothing")

# --quiet-questions takes the word typed after it, never a later one
t21, t22 = task("kept one"), task("kept two")
run("t-prerelease", t21, "built")
before_bytes = open(LEDGER, "rb").read()
run("t-release", "--quiet-questions", "--project", "proj", "Shipped.", code=1)
run("t-done", t22, "Result", "--quiet-questions", "--auto-size", "more text", code=1)
# a missing value is missing wherever --quiet-questions stands
run("t-release", "--project", "--quiet-questions", "already sent", "proj", "Shipped.", code=1)
run("t-done", t22, "Result", "--note", "--quiet-questions", "already sent", "more text", code=1)
ok(open(LEDGER, "rb").read() == before_bytes, "a flag without its reason changes nothing")
# the good forms, the options before, between and after the words
t24, t25 = task("any order"), task("any order too")
run("t-done", t24, "--quiet-questions", "sent", "Result", "--note", "seen")
run("t-done", t25, "Result", "--note", "seen", "--quiet-questions", "sent", "--auto-size")
run("t-release", "--quiet-questions", "sent", "--dry-run", "--project", "proj", "Shipped.")
run("t-release", "--project", "proj", "--quiet-questions", "sent", "--dry-run", "Shipped.")

# --task takes task numbers only
q_num = question("numbers")
t23 = task("numbered")
before_bytes = open(LEDGER, "rb").read()
for value in ("Q%d" % t23, ""):
	run("q-write", q_num, "--note", "--task", value, "It is pending.", code=1)
ok(open(LEDGER, "rb").read() == before_bytes, "no question number and no empty value as a task")


@contextlib.contextmanager
def at_link(do):
	"""Run DO just before the write that carries the link, or the late result, of a message."""
	from smk.ledger import append
	real, done_ = append.ledger_append, []

	def hook(evs, *a, **k):
		if not done_ and any(e.get("event") == "link" and e.get("answers") or e.get("event") == "notice" and e.get("task") for e in evs):
			done_.append(1)
			do()
		return real(evs, *a, **k)
	append.ledger_append = hook
	try:
		yield
	finally:
		append.ledger_append = real


# a reopen and a new result between the saved text and the link: no old result after the new one
q_stale = question("stale")
t24 = task("stale work")
run("t-done", t24, "old result")


def again():
	run("t-reopen", t24)
	run("t-done", t24, "new result")


with at_link(again):
	run("q-write", q_stale, "--note", "--task", t24, "I will post the numbers.")
ok("new result" in texts(q_stale)[-1] and not any("old result" in x for x in texts(q_stale)), "no stale result: %s" % texts(q_stale))


# an interrupted note with a link can be repeated
def stop():
	raise KeyboardInterrupt


q_cut = question("cut")
t25 = task("cut work")
with at_link(stop):
	try:
		run("q-write", q_cut, "--note", "--task", t25, "I will post progress.")
	except KeyboardInterrupt:
		pass
run("q-write", q_cut, "--note", "--task", t25, "I will post progress.")
run("t-done", t25, "Cut done.")
ok(any("Cut done." in x for x in texts(q_cut)), "the repeated command links the task: %s" % texts(q_cut))

# a promise written by --replace after a result is still an open one
q_edit = question("edited")
t26 = task("edited work")
run("t-link", t26, "--q", q_edit)
run("t-done", t26, "Sent before the edit.")
run("q-write", q_edit, "--replace", "I will update you here. (a) yes (b) no")
ok("Q%d " % q_edit in run("q-promises"), "the edited message is the last one written")

# an option of the command ends an --action group; these calls are refused and store nothing
q_act = question("action")
for extra in (("--task", t20), ("--note",), ("--replace",)):
	out = run("q-write", q_act, "--replace", "Now? (a) start (b) stop", "--action", "Run", "demo.sh", *extra, code=1)
	ok("Now?" not in str(texts(q_act)), out)

# two processes at once
q_two = question("two")
t12, t13 = task("left"), task("right")
for t in (t12, t13):
	run("t-link", t, "--q", q_two)
procs = [start("t-done", t, "Done %d." % t) for t in (t12, t13)]
ok(all((p.communicate(timeout=600), p.returncode)[1] == 0 for p in procs), "both close")
ok(len(texts(q_two)) == 2, str(texts(q_two)))
t14 = task("twice")
run("t-link", t14, "--q", q_two)
for p in [start("t-done", t14, "Same.") for _ in range(2)]:
	p.communicate(timeout=600)
ok(len(texts(q_two)) == 3, "two closes of one task: %s" % texts(q_two))
# the dashboard page: an unread task message is a reply to read, also on a closed question, which then is listed
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "session-master-kit", "assets", "v2", "app.js"), encoding="utf-8") as f:
	page = f.read()
ok("|| (!!q.notice && !q.read));" in page, "questionHasReply counts an unread task message")
ok("other.filter(q => q.turn === 'closed' && q.notice && q.read !== true && !this.questionWaits(q))" in page, "closed question with an unread task message is listed")
if tkit.failures():
	sys.exit("%d checks failed" % tkit.failures())
print("OK test-kit-question-notices")
