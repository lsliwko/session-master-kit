#!/usr/bin/env python3
"""A main job of kind test needs a reason: refused without one, stored, shown and counted (any OS but Windows, stdlib only).
Usage: python3 -I tests/default/test-kit-queue-why.py [KIT_ROOT]"""
import json
import os
import sys
import time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
import queue_fixture as fx  # noqa: E402
del sys.path[:2]

if os.name == "nt":
	print("SKIP the job queue tests need POSIX")
	sys.exit(0)
ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ok = tkit.ok
Q = fx.load(ROOT)
store = Q.store
WHY = "compares two measured times"

with fx.Env(Q) as env:
	env.machines([env.local("a")])
	jobs = lambda: store.load()["jobs"]

	def add(*options):
		return env.cli("add", *options, "--", "true")

	for name, options in (("no reason", ()), ("an empty reason", ("--why-main", "")), ("a reason of 14 letters", ("--why-main", "abcdefg hijklmn 12345"))):
		code, out = add("--kind", "test", *options)
		ok(code == 2 and not jobs() and "--why-main" in out and "--background" in out and "require_why_main" in out,
		   "a test job with %s is refused with one line and nothing is queued" % name, out)
		ok(len(out.strip().splitlines()) == 1, "the refusal is one line (%s)" % name, out)
	ok(add("--kind", "test", "--why-main", "abcdefgh ijklmno")[0] == 0 and jobs()[-1]["why_main"] == "abcdefgh ijklmno", "15 letters are enough")
	ok(add("--kind", "test", "--background", "--title", "bg")[0] == 0 and "why_main" not in jobs()[-1], "a background job needs none")
	ok(add("--kind", "test", "--background", "--why-main", WHY, "--title", "bg2")[0] == 0 and "why_main" not in jobs()[-1],
	   "the reason of a background job is not kept")
	ok(add("--kind", "build", "--title", "build")[0] == 0 and add("--title", "plain")[0] == 0, "other kinds are not concerned")
	code, out = add("--kind", "test", "--title", "shown", "--why-main", "  needs  the screen of this machine ")
	number = jobs()[-1]["id"]
	ok(code == 0 and json.loads(env.cli("show", str(number))[1])["why_main"] == "needs the screen of this machine", "`queue show` names the reason", out)
	ok("main: needs the screen of this machine" in env.cli("status")[1], "`queue status` names the reason of a waiting job")
	view = store.view()
	ok(next(j for j in view["jobs"] if j["id"] == number)["why_main"] == "needs the screen of this machine", "the view of the page has it")

	env.machines([env.local("a")], require_why_main=False)
	ok(add("--kind", "test", "--title", "off")[0] == 0, "the setting off asks for nothing")
	env.machines([env.local("a")], require_why_main=["game", "pack"])
	ok(add("--kind", "game", "--title", "g")[0] == 2 and add("--kind", "test", "--title", "t2")[0] == 0, "a list names the kinds")
	env.machines([env.local("a")], require_why_main="yes")
	ok(add("--kind", "test", "--title", "t3")[0] == 2, "a value that is no list keeps the default")

	# 24 h: ended main jobs, not background jobs, not agent rows, not older ones
	env.machines([env.local("a")])
	now = time.time()

	def ended(why, ago=60.0, **more):
		return dict({"state": "done", "exit_code": 0, "why_main": why, "started_ts": now - ago - 5, "ended_ts": now - ago}, **more)

	rows = [ended("one one one one"), ended("one one one one"), ended("one one one one"), ended("two two two two"), ended("two two two two"),
	        ended("three three three"), ended("zzz four four four"), ended(None), ended("old old old old old", ago=90000),
	        ended("back back back back", **{"class": "background"}), ended("never started here", started_ts=None)]

	def fill(state):
		base = dict(state["jobs"][-1])
		state["jobs"] = [dict(base, id=100 + i, **row) for i, row in enumerate(rows)]
		for job in state["jobs"]:
			if job["why_main"] is None:
				del job["why_main"]
		state["next"] = 200

	store.update(fill)
	view = store.view()
	ok(view["counts"]["main_24h"] == 8, "main jobs that ran in 24 h", str(view["counts"]))
	ok(view["main_reasons"] == [["one one one one", 3], ["two two two two", 2], ["three three three", 1]], "the three most frequent reasons",
	   str(view["main_reasons"]))
	out = env.cli("status")[1]
	ok("main jobs in 24 h: 8; reasons: one one one one (3), two two two two (2), three three three (1)" in out, "`queue status` counts them", out)

page = tkit.read(tkit.kit_path("assets/v2/index.html", root=ROOT))
ok("job.why_main" in page and "counts?.main_24h" in page, "the Queue panel shows the reason and the count")
print("FAILS: %d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
