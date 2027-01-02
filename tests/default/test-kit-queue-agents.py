#!/usr/bin/env python3
"""Agent jobs in the queue without its service and without any agent (any OS but Windows, stdlib only): conditions, approval, room, brief
and base, order and holds, the hand-in, the wrapper before the launcher, what became of a start, the posts to the master.
Usage: python3 -I tests/default/test-kit-queue-agents.py [KIT_ROOT]"""
import contextlib
import io
import json
import os
import subprocess
import sys
import threading
import time
from unittest import mock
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
store, plan = Q.store, Q.plan
from smk.agents import listening, workdirs  # noqa: E402
from smk.jobqueue import agent_job, service, starts  # noqa: E402
from smk.session import home, inbox, master_lock, processes, running  # noqa: E402

NOW = time.time()
HERE = tkit.temp_dir("queue-agents-")
FREE = {"load": 1.0, "mem_pct": 80.0, "mem_total_gb": 48.0, "disk_gb": 100.0, "agents": 0, "last_start": 0, "running_since": [], "quiet": False, "max_agents": 0}
os.makedirs(home.STATE, exist_ok=True)
os.makedirs(os.path.join(HERE, "bin"))
with open(os.path.join(HERE, "bin", "claude"), "w") as f:	# a provider that is not installed starts nothing
	f.write("#!/bin/sh\nexit 1\n")
os.chmod(f.name, 0o755)
os.environ["PATH"] = os.path.dirname(f.name) + os.pathsep + os.environ["PATH"]


def file(name, text=""):
	path = os.path.join(HERE, name)
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "w", encoding="utf-8") as f:
		f.write(text)
	return path


def start_of(pid):
	return processes.proc_row(pid)["start"]


def lock(fence=5, pid=None):
	pid = pid or os.getpid()
	with open(master_lock.LOCK, "w") as f:
		json.dump({"pid": pid, "lstart": start_of(pid) if pid == os.getpid() else "Mon Jan  1 00:00:00 2001", "fence_token": fence, "provider": "claude", "name": "m"}, f)


def registry(*rows):
	with open(running.PROCS, "w") as f:
		json.dump(list(rows), f)
	starts.agent_asks._procs[0] = None


def ran(job, status="STATUS: DONE", report="QUESTIONS: none", alive=False, rc=0, run="r1", added=None, **more):
	"""A registry entry of a run, with its status file and report."""
	work = os.path.join(HERE, "work", job)
	file("work/%s/report.md" % job, report + "\n")
	path = file("work/%s/status.md" % job, "2026-01-01 10:00 begun\n%s\n" % status)
	pid = {"worker_pid": os.getpid(), "worker_lstart": start_of(os.getpid())} if alive else \
		{"worker_pid": 99999999, "worker_lstart": "x", "worker_exit": True, "worker_rc": rc}
	stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(NOW - 9999 if added is None else added))
	return dict({"kind": "agent", "agent": job, "run_id": run, "work_dir": work, "status": path, "added": stamp}, **dict(pid, **more))


def settings(launchers=None, runners=(), **agents):
	with open(os.environ["SMK_QUEUE_SETTINGS"], "w") as f:
		json.dump({"machine": {"runners": list(runners), "agents": dict({"enabled": True, "gap_seconds": 0, "launchers": launchers or {}}, **agents)}}, f)


BRIEF = file("brief.md", "Do it.\n")


def row(job="one", number=None, **start):
	r = agent_job._row("agent", job, 1, dict({"job": job, "brief": BRIEF, "sha": starts.sha_of(BRIEF), "providers": ["claude"], "fence": 5}, **start))
	return dict(r, id=number) if number else r


def put(*rows):
	return [agent_job._hand_in(r) for r in rows]


def look(room=FREE, provider=None, **more):
	why, blind = starts.room(dict(FREE, **room), store.agent_settings(), NOW)
	return dict({"lock": starts.live_lock(), "hold": starts.held_all(), "room": why, "blind": blind, "listens": True,
	             "provider": lambda name, kind: (provider or {}).get(name)}, **more)


def decided(values=None, now=NOW, **kw):
	state = store.load()
	facts = starts.Facts(state, now)
	facts._values = values or {}
	return starts.decide(state, facts, store.agent_settings(), look(**kw))


class Env(fx.Env):
	def __enter__(self):
		super().__enter__()
		settings()
		lock()
		registry()
		for name in ("INBOX", "OFFSET"):
			path = getattr(master_lock, name, None)
			if path and os.path.exists(path):
				os.remove(path)
		return self


no_disk_stop = mock.patch.object(starts.disk_guard, "agent_start", lambda *a: None)
no_disk_stop.start()

# ---- the words of --when ----
ok(starts.parse_when("t5, agent x, job 12, q8=(A), date 2026-12-27T08:00, version 1.2.3, file /a/b, patch /p.txt in /d") ==
   ["T5", "agent x", "job 12", "Q8=a", starts.parse_when("date 2026-12-27T08:00")[0], "version 1.2.3", "file /a/b", "patch /p.txt in /d"],
   "all words of --when", str(starts.parse_when("t5,agent x,q8=(A)")))
for bad in ("", "T5,", "soon", "author", "file", "job x"):
	try:
		starts.parse_when(bad)
		ok(False, "refused: --when %r" % bad)
	except ValueError:
		ok(True, "refused: --when %r" % bad)

# ---- conditions ----
with Env(Q):
	facts = starts.Facts({"jobs": []}, NOW)
	CLOSED = {"stage": "closed", "completion": "c"}
	facts._values = {"T1": {"stage": "open"}, "T2": dict(CLOSED), "c": {"outcome": "done"}, "T3": dict(CLOSED, completion="x"), "x": {"outcome": "cancelled"},
	                 "T4": {"stage": "prerelease"}}
	said = lambda ref, r=None: starts.condition(ref, r or row(number=50), facts)[0]
	ok([said("T%d" % n) for n in range(1, 6)] == ["wait", "ok", "never", "ok", "never"], "tasks: open, done, cancelled, before the release, unknown")

	PROMPT = "Which one?\n(a) Keep it.\n(b) Drop it, *all* of it\n"

	def answered(*turns):
		facts._values = {"Q8": {"last": len(turns)}, **{"Q8/%d" % (i + 1): t for i, t in enumerate(turns)}}

	asked = {"turn": "ask", "side": "master", "ask": True, "text": PROMPT}
	answered(asked)
	ok(said("Q8") == said("Q8=a") == "wait", "an open question waits")
	for text, plain, want in (("a", "ok", "ok"), ("(a)", "ok", "ok"), ("(A) Keep it.", "ok", "ok"), ("(a), but not today", "ok", "ask"),
	                          ("(a) (author in chat: yes)", "ok", "ask"), ("(a) Keep it. Then tell me", "ok", "ask"), ("yes", "ok", "ask"), ("(b)", "ok", "never")):
		answered(asked, {"turn": "answer", "side": "author", "text": text})
		ok((said("Q8"), said("Q8=a")) == (plain, want), "answer %r" % text, str((said("Q8"), said("Q8=a"))))
	answered(asked, {"turn": "answer", "side": "author", "text": "a"}, dict(asked))
	ok(said("Q8=a") == "wait", "asked again: the old answer no longer counts")
	answered(asked, {"turn": "answer", "side": "author", "text": "(b)"})
	other = row(number=51, when=["Q8=b"])
	facts.state = {"jobs": [other]}
	ok(said("Q8=a") == "drop", "another row waits for the choice that was made: this one is removed")
	facts.state = {"jobs": []}
	kept = row(number=50, passed={"Q8=a": "(a), but not today"})
	answered(asked, {"turn": "answer", "side": "author", "text": "(a), but not today"})
	ok(said("Q8=a", kept) == "ok", "a released remark counts")
	answered(asked, {"turn": "answer", "side": "author", "text": "(a), but never"})
	ok(said("Q8=a", kept) == "ask", "another remark later does not")

	# a question that asks an approval: consent is given by an approval only, and by no release of another decision
	def by_decision(*turns):
		thread = [{"side": t["side"], "text": t["text"], **({"followup": True} if t["turn"] == "followup" else {})} for t in turns]
		facts._values = {"Q8": {"last": len(turns), "turn": "closed" if closed else "master"}, **{"Q8/%d" % (i + 1): t for i, t in enumerate(turns)}}
		facts._threads = {8: {"approval": True, "starter": "master", "turn": "closed" if closed else "master", "messages": [dict(thread[0], asks=True), *thread[1:]]}}
		return said("Q8"), said("Q8=a"), starts.accepts("Q8=a", row(number=50), facts)
	says = lambda kind, text: {"turn": kind, "side": "author", "text": text}
	redo, more = says("answer", "Redo requested\nbrighter"), says("followup", "and one more thing")
	for closed in (False, True):
		for name, turns, want in (
				("approved", [says("answer", "Approved A (a.png)")], ("ok", "ok", None)),
				("approved by its letter alone", [says("answer", "Approved A")], ("ok", "ok", None)),
				("approved with a note", [says("answer", "Approved A (a.png)\nthinner next time")], ("ok", "ask", "Approved A (a.png)\nthinner next time")),
				("another picture with a note", [says("answer", "Approved B (b.png)\nthinner")], ("ok", "never", None)),
				("a redo", [redo], ("never", "never", None)),
				("a redo and a message after it", [redo, more], ("never", "never", None) if closed else ("wait", "wait", None))):	# open: the talk goes on
			ok(by_decision(asked, *turns) == want, "approval, %s%s" % (name, ", closed" if closed else ""), str(by_decision(asked, *turns)))
	ok(said("Q8=a", row(number=50, passed={"Q8=a": redo["text"]})) == "never", "a redo accepted by an earlier release does not count")
	facts._threads = None

	# a merged question: the condition follows to the open one, unless the merged one had its answer
	def merged(*source):
		answered(asked)
		facts._values = {"Q8": {"turn": "author", "last": len(source)}, **{"Q8/%d" % (i + 1): t for i, t in enumerate(source)},
		                 "Q8/merge/x": {"into": 9, "order": [1, 0]}, "Q9": {"turn": "author", "last": 1}, "Q9/1": asked}
	merged(asked)
	ok(starts.condition("Q8", row(number=50), facts) == ("wait", "waits for your answer to Q9") and said("Q8=a") == "never",
	   "merged: waits for the open one; a choice letter is not carried over", str([starts.condition(r, row(number=50), facts) for r in ("Q8", "Q8=a")]))
	facts._values.update({"Q9": {"turn": "answered", "last": 2}, "Q9/2": {"turn": "answer", "side": "author", "text": "x"}})
	ok(said("Q8") == "ok", "the answer to the open one releases")
	merged(asked, {"turn": "answer", "side": "author", "text": "a"})
	ok(said("Q8") == said("Q8=a") == "ok", "answered before the merge: the answer counts")

	later = starts.parse_when(time.strftime("date %Y-%m-%dT%H:%M", time.localtime(NOW + 600)))[0]
	ok(said(later) == "wait", "a date to come")
	facts.now = NOW + 700
	ok(said(later) == "ok", "a date that passed, also in a sleep")
	facts.now = NOW
	ok(said("file " + BRIEF) == "ok" and said("file %s/none" % HERE) == "wait", "files")
	file("tree/a.txt", "one\n")
	PATCH = file("p.patch", "--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-one\n+two\n")
	ref = "patch %s in %s/tree" % (PATCH, HERE)
	ok(said(ref) == "wait", "a patch that is not in the folder")
	file("tree/a.txt", "two\n")
	ok(said(ref) == "ok", "a patch that is in the folder")
	file("tree/a.txt", "three\n")
	ok(said(ref) == "wait" and said(ref, row(number=1, passed={ref: True})) == "ok", "a patch seen once stays accepted")
	file("tree/a.txt", "two\none\n")
	ok(said(ref) == "wait", "a patch that fits both ways, moved, is not taken as applied")

	registry(ran("note", status="", report="STATUS: DONE in prose\nQUESTIONS: none"))
	verdict, reason = starts.condition("agent note", row(number=50), facts)
	ok(verdict == "wait" and "STATUS: DONE" in reason, "waiting for a standalone status", reason)
	file("work/note/final.md", "STATUS: DONE\nQUESTIONS: none\n")
	ok(said("agent note") == "ok", "a standalone line in final.md releases the follower")
	file("work/note/report.md", "QUESTIONS: which?\n")
	ok(said("agent note") == "failed", "an open question in either report still holds it")
	registry(ran("written", status="", report="STATUS: DONE\nQUESTIONS: none"))
	ok(said("agent written") == "ok", "a standalone line in report.md releases the follower")
	registry(ran("good"), ran("asks", report="QUESTIONS: which one?"), ran("bad", status="STATUS: FAILED x"), ran("runs", alive=True), ran("rc", rc=3),
		         ran("dot", report="QUESTIONS: None."), ran("decided", report="QUESTIONS: which one?\nQUESTIONS: decided: the first"))
	ok([said("agent " + n) for n in ("good", "asks", "bad", "runs", "rc", "never-ran")] == ["ok", "failed", "failed", "wait", "failed", "wait"],
	   "agents: well, asking, failed, running, exit code, never ran", str([starts.condition("agent " + n, row(number=50), facts) for n in ("good", "asks", "rc")]))
	ok([said("agent " + n) for n in ("dot", "decided")] == ["ok", "ok"], "`QUESTIONS: None.` and a question the master marked as decided hold nothing")
	with open(master_lock.INBOX, "w") as f:
		f.write(json.dumps({"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "from": "posted", "text": "QUESTION: this or that?", "run_id": "r1"}) + "\n")
	registry(ran("posted"))
	facts._posts = None
	ok(said("agent posted") == "failed", "an agent whose post to the master is not read did not end well")
	POSTED = dict(row("posted", 40), state="failed", ended_ts=NOW, why=starts.condition("agent posted", row(number=50), facts)[1].partition("agent ")[2])
	facts.state = {"jobs": [POSTED]}
	ok(said("job 40") == "failed", "nor its queue job")
	shown = dict(facts.entry("posted"))
	accepted = {ref: starts.accepts(ref, row(number=50), facts) for ref in ("agent posted", "job 40")}
	ok(all(said(ref, row(number=50, passed=accepted)) == "ok" for ref in accepted), "a release accepts it", str(accepted))
	for change, want in (({"state": "waiting", "why": None}, "wait"), ({"state": "cancelled", "why": None}, "never"), ({"why": "exit code 1"}, "failed")):
		facts.state = {"jobs": [dict(POSTED, **change)]}
		ok(said("job 40", row(number=50, passed=accepted)) == want, "a release accepts no job that is %s" % (change.get("state") or "failed for another reason"),
		   said("job 40", row(number=50, passed=accepted)))
		ok(starts.accepts("job 40", row(number=50), facts) is None, "nor does a new release")
	facts.state = {"jobs": [dict(POSTED, state="waiting")]}
	ok(said("agent posted", row(number=50, passed=accepted)) == "wait", "an agent that waits for another run is not accepted")
	facts.state = {"jobs": [POSTED]}
	registry(dict(shown, run_id="r2"))
	with open(master_lock.INBOX, "a") as f:
		f.write(json.dumps({"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "from": "posted", "text": "NOTE", "run_id": "r2"}) + "\n")
	facts._posts = None
	ok(said("agent posted", row(number=50, passed=accepted)) == "failed", "of this run only")
	registry(ran("bad", status="STATUS: FAILED x"))
	ok(starts.accepts("agent bad", row(number=50), facts) is None, "a failed agent is not accepted")
	registry(shown)
	with open(master_lock.CURSOR, "w") as f:
		f.write("1")
	facts._posts = None
	ok(said("agent posted") == "ok", "once the post is read it ended well")
	facts.state = {"jobs": []}
	os.remove(master_lock.CURSOR)
	registry(ran("good", launcher_pid=os.getpid(), launcher_lstart=start_of(os.getpid())))
	ok(said("agent good") == "wait", "the launcher is not gone yet")

# ---- room ----
with Env(Q):
	cfg = dict(store.agent_settings(), max=8, max_load=12, gap_seconds=90)
	room = lambda **kw: starts.room(dict(FREE, **kw), cfg, NOW)[0]
	ok(room() is None, "room")
	for name, bad, text in (("load", {"load": 14.1}, "load 14.1, limit 12"), ("memory", {"mem_pct": 31.0}, "memory 31 percent free, 35 needed"),
	                        ("disk", {"disk_gb": 9.0}, "disk 9 GB free, 10 needed"), ("number", {"agents": 8}, "8 agents run, limit 8"),
	                        ("gap", {"last_start": NOW - 50}, "next start in 40 s"), ("own limit of the machine", {"agents": 3, "max_agents": 3}, "3 agents run, limit 3"),
	                        ("quiet run", {"quiet": True}, "a quiet heavy run holds this computer")):
		ok(room(**bad) == text, "no room: " + name, str(room(**bad)))
	for key in ("load", "mem_pct", "disk_gb"):
		ok(starts.room(dict(FREE, **{key: None}), cfg, NOW)[1] is True and "cannot be read" in room(**{key: None}), "a missing reading is no room: " + key)
		ok(starts.room(dict(FREE, **{key: None}), dict(cfg, max_load=0, min_free_mem_pct=0, min_disk_gb=0), NOW) == (None, False), "a limit of 0 is off: " + key)
	young = {"running_since": [NOW - 100, NOW - 200, NOW - 9999]}
	ok(room(load=7.9, **young) is None and room(load=8.0, **young) == "load 12.0, limit 12 (2 young agents counted in)", "young agents count on top of the load",
	   str(room(load=8.0, **young)))
	ok(room(mem_pct=36.0, mem_total_gb=20.0, **young) == "memory 31 percent free, 35 needed (2 young agents counted in)", "and off the memory",
	   str(room(mem_pct=36.0, mem_total_gb=20.0, **young)))
	ok(room(agents=8, max_agents=0) and starts.room(dict(FREE, agents=99), dict(cfg, max=0), NOW)[0] is None, "max 0 is off")
	registry(ran("by-hand", alive=True, added=NOW - 30))
	seen = starts.readings({"jobs": []})
	ok(seen["agents"] >= 1 and [t for t in seen["running_since"] if abs(t - NOW + 30) < 2] and abs(seen["last_start"] - NOW + 30) < 2,
	   "an agent that was started by hand counts as young", str(seen))
	begun = dict(row("fresh", 7), state="copying", started_ts=NOW)
	seen = starts.readings({"jobs": [begun]})
	ok(abs(seen["last_start"] - NOW) < 2 and starts.readings({"jobs": [begun]}, 7)["last_start"] < NOW - 20, "a start under way counts, but not for itself")

# ---- approval, stop, order, one failure ----
with Env(Q):
	a, b, c = put(row("one"), row("two", when=["job 1"]), row("three"))
	out = decided()
	ok(out["start"] == a and out["why"] == {b: "waits for job 1", c: "starts after job 1"}, "one start per look, in order", str(out))
	for fence in (4, 6):
		lock(fence)
		out = decided()
		ok(out["start"] is None and "new master" in out["why"][a], "another fence number holds: %d" % fence, str(out))
	lock(5, 99999999)
	with mock.patch.object(master_lock, "live_lock", side_effect=AssertionError("elected")):
		out = decided()
		ok(out["start"] is None and out["why"][a] == "waits for a live master", "no live master: nothing starts and none is elected", str(out))
	lock()
	registry(ran("one", status="STATUS: FAILED x"))
	store.update(lambda s: store.job(s, a).update(state="failed"))
	out = decided()
	ok(out["start"] == c and "FAILED" in out["why"][b] and not out["tell"], "a failure stops its followers only", str(out))
	ok(decided(listens=False)["tell"].get(b), "without a listener the queue itself tells of it")
	store.update(lambda s: store.job(s, a).update(state="waiting"))
	registry()
	ok("number 1 of 3" in store.action("move", b, where="up"), "move up")
	ok([r["id"] for r in starts.section(store.load())["rows"]] == [b, a, c], "the list shows the new order")
	out = decided()
	ok(out["start"] == a and out["why"][b] == "waits for job 1 (below)", "a row that was moved above its predecessor still waits for it", str(out))
	store.action("move", c, where="before", other=b)
	ok([r["id"] for r in starts.section(store.load())["rows"]] == [c, b, a], "move before")
	store.action("move", c, where="down")
	store.action("move", a, where="top")
	ok([r["id"] for r in starts.section(store.load())["rows"]] == [a, b, c], "down and top")
	for bad in ({"where": "up"}, {"where": "before", "other": 99}, {"where": "x"}):
		try:
			store.action("move", a, **bad)
			ok(False, "refused: move %s" % bad)
		except ValueError:
			ok(True, "refused: move %s" % bad)
	d, = put(row("four"))
	ok([r["id"] for r in starts.section(store.load())["rows"]][-1] == d, "a new row comes last")
	store.action("hold", a)
	out = decided()
	ok(out["start"] == c and out["why"][a] == "held: by hand", "a held row lets the others pass", str(out))
	store.action("release", a)
	starts.hold_all("a reason")
	ok(decided()["start"] is None and "a reason" in decided()["why"][a], "a hold of all")
	ok(starts.stopped(row(number=9), {}, starts.live_lock()), "the hold is read again right before the start")
	starts.release_all()
	store.action("pause")
	ok(decided()["why"][a] == "the queue is paused", "a paused queue starts no agent")
	store.action("resume")
	ok(decided(provider={"claude": "claude 8 percent left, 10 kept"})["why"][a].startswith("claude 8 percent"), "the provider has no quota")
	store.update(lambda s: store.job(s, c)["start"].update(providers=["claude", "gpt"]))
	ok(decided(provider={"claude": "no quota"})["start"] == c, "a row with a second provider passes")
	registry(ran("one", run="r9", added=NOW))
	out = decided()
	ok("by hand" in out["tell"].get(a, ""), "the job was started by hand meanwhile: the master is asked", str(out))


# ---- brief and base ----
with Env(Q):
	work = os.path.join(workdirs.agents_folder(), "job")
	named = starts.named_files("Read `%s` and %s/none.txt, not %s/*.md, `%s/<X>/a`, https://a.b/c/d, a/b/c, %s/x.\nStatus: %s/job.md" % (BRIEF, HERE, HERE, HERE, work, HERE), work, "job")
	ok(named == [BRIEF, HERE + "/none.txt"], "the files a brief names", str(named))
	text = file("named.md", "Use %s/late.txt\n" % HERE)
	base = os.path.join(HERE, "base")
	file("base/a.txt", "1")
	files = starts.tree_files(base)
	n = agent_job._hand_in(row("one", brief=text, sha=starts.sha_of(text), base=base, base_id=agent_job._base_id(files), expect=[HERE + "/late.txt"]), files)
	ok(decided()["why"][n] == "waits for the file %s/late.txt" % HERE, "an expected file", str(decided()))
	file("late.txt")
	ok(decided()["start"] == n, "it is there")
	file("base/a.txt", "2")
	file("base/b.txt", "2")
	ok(decided()["tell"] == {n: "held: base changed: 2 files"}, "another base", str(decided()))
	file("named.md", "Use something else\n")
	out = decided()
	ok(out["start"] is None and "brief" in out["tell"][n], "another brief", str(out))
	with mock.patch.object(processes, "session_pid", lambda *a: os.getpid()):
		agent_job.release(str(n))
	ok(decided()["start"] == n, "the release accepts the present brief and base", str(decided()))

# ---- an agent that ended well and posted to the master ----
with Env(Q):
	first, then = put(row("one"), row("two"))
	store.update(lambda s: store.job(s, then)["start"].update(when=["job %d" % first]))
	registry(ran("one", added=NOW - 50))
	with open(master_lock.INBOX, "w") as f:
		f.write(json.dumps({"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "from": "one", "text": "NOTE", "run_id": "r1"}) + "\n")

	def ended():
		well, why = starts.verdict_of(starts.Facts({"jobs": []}).entry("one"), starts.Facts({"jobs": []}))
		store.update(lambda s: store.job(s, first).update(state="failed", why=why, ended_ts=time.time(), run="q", start=dict(
			store.job(s, first)["start"], begun={"run": "q", "at": NOW - 60, "pid": 1, "start": "x", "run_id": "r1", "seen": "r1"})))
		return well

	ok(ended() is False and decided()["start"] is None, "its follower waits while the post is not read")
	with mock.patch.object(processes, "session_pid", lambda *a: os.getpid()):
		agent_job.release(str(then))
	ok(decided()["start"] == then, "`queue release` of the follower accepts it", str(decided()))
	store.update(lambda s: store.job(s, then)["start"].update(passed={}))
	ok(decided()["start"] is None, "without the release it waits")
	with open(master_lock.CURSOR, "w") as f:
		f.write("1")
	with mock.patch.object(starts, "look_now", lambda *a: look()):
		seen = agent_job.Starter().look(True)
	store.update(lambda s: agent_job.Starter.apply(s, seen))
	ok(store.job(store.load(), first)["state"] == "done" and store.job(store.load(), first)["why"] is None, "when the post is read the job counts as done",
	   str(store.job(store.load(), first)["why"]))
	ok(decided()["start"] == then, "and its follower starts", str(decided()))
	os.remove(master_lock.CURSOR)

# ---- hand-in and release ----
STUB = file("launcher.py", """import json, os, sys
with open(%r, "a") as f:
	f.write(json.dumps([sys.argv[1:], {k: v for k, v in os.environ.items() if k == "TASK" or k.startswith("SMK_") and k != "SMK_QUEUE_DIR"}]) + "\\n")
text = open(sys.argv[-1]).read()
print("the reason")
sys.exit(int(text.split("exit")[1].split()[0]) if "exit" in text else 0)
""" % os.path.join(HERE, "calls"))
stub = {"claude": [sys.executable, "-I", STUB]}


def calls():
	path = os.path.join(HERE, "calls")
	lines = [json.loads(line) for line in open(path)] if os.path.exists(path) else []
	if lines:
		os.remove(path)
	return lines


with Env(Q) as env:
	settings(stub)
	code, out = env.cli("agent", "one", BRIEF, "--task", "7")
	ok(code == 2 and "only the live master" in out, "not the master: refused", out)
	mine = mock.patch.object(processes, "session_pid", lambda *a: os.getpid())
	mine.start()
	code, out = env.cli("agent", "one", BRIEF, "--task", "7", "--provider", "claude", "--kind", "code", "--limit", "90", "--priority", "2", "--when", "file %s/x" % HERE)
	ok(code == 0 and "queue job 1 added: agent one; base not pinned" in out, "handed in", out)
	seen = calls()
	ok(len(seen) == 1 and seen[0][0] == ["--check", "--kind", "code", "--limit", "90", "one", BRIEF] and seen[0][1].get("TASK") == "7", "the launcher checked it", str(seen))
	ok(store.load()["jobs"][0]["start"]["fence"] == 5 and store.load()["jobs"][0]["priority"] == 2, "the approval is saved")
	refuse = file("refuse.md", "exit 2")
	for args, text in ((("one", BRIEF, "--task", "7", "--provider", "claude"), "in the queue already"), (("two", refuse, "--task", "7", "--provider", "claude"), "the reason"),
	                   (("two", BRIEF), "--task"), (("two", HERE + "/none.md", "--task", "7"), "cannot be read"),
	                   (("two", file("gone.md", "Read %s/gone.txt" % HERE), "--task", "7", "--provider", "claude"), "gone.txt"),
	                   (("two", BRIEF, "--task", "7", "--when", "job 99", "--provider", "claude"), "never hold"), (("two", BRIEF, "--task", "7", "--nice", "3"), "--nice"),
	                   (("two", BRIEF, "--task", "7", "--provider", "claude,gpt", "--model", "m"), "one provider")):
		code, out = env.cli("agent", *args)
		ok(code == 2 and text in out and len(store.load()["jobs"]) == 1, "refused: %s" % (args[2:] or args,), out)
	code, out = env.cli("agent", "two", file("quota.md", "exit 4"), "--task", "7", "--provider", "claude", "--follow-up")
	ok(code == 0, "no quota now is no reason against a hand-in", out)
	code, out = env.cli("next", "look at it", "--when", "job 1")
	ok(code == 0 and store.load()["jobs"][-1]["kind"] == "next", "a reminder", out)
	settings(stub, enabled=False)
	code, out = env.cli("agent", "off", BRIEF, "--task", "7")
	ok(code == 2 and "switched off" in out, "switched off: refused", out)
	settings(stub, runners=[env.local("agents"), env.local(starts.PLACE)])
	ok([r["name"] for r in store.settings()[0]] == ["agents"], "a machine may be called agents, the name of the place is refused")
	settings(stub)
	lock(6)
	ok(starts.section(store.load())["rows"][0]["job"] == "one" and Q.cli.claim_line() == "queue: 2 agents and 1 reminders wait, 2 need your release (`queue status --agents`)",
	   "the line at the claim", str(Q.cli.claim_line()))
	with mock.patch.dict(os.environ, SMK_AGENT_JOB="x", SMK_AGENT_RUN="r"), mock.patch.object(agent_job.agent_commands, "_is_the_master", lambda: False):
		code, out = env.cli("release", "all")
		ok(code == 2 and "only the live master" in out, "a release by an agent is refused", out)
		ok(env.cli("cancel", "1")[0] == 2, "and its cancel")
	with mock.patch.dict(os.environ, SMK_QUEUE_RUN="r"):
		ok(env.cli("release", "all")[0] == 2, "and one from a queue job")
	store.action("hold", 2)
	starts.hold_all("x")
	code, out = env.cli("release", "all")
	ok(code == 0 and "still held on their own: 2" in out and not starts.held_all() and {r["start"]["fence"] for r in store.load()["jobs"] if r["kind"] == "agent"} == {6},
	   "release all", out)
	ok(env.cli("release", "2")[0] == 0 and not store.job(store.load(), 2)["start"]["held"], "release one")
	ok(env.cli("hold", "agents")[0] == 0 and starts.held_all()["why"] == "by hand", "hold agents")
	ok("agents, in this order (HELD: by hand)" in env.cli("status")[1] and "reminder" in env.cli("status", "--agents")[1], "queue status shows them", env.cli("status")[1])
	with mock.patch.object(home, "STATE", os.path.join(HERE, "other-installation")):
		starts.hold_all("theirs")
	starts.release_all()
	with mock.patch.object(home, "STATE", os.path.join(HERE, "other-installation")):
		starts.hold_all("theirs")
	ok(not starts.held_all(), "the hold of another installation is not this one's")
	with mock.patch.object(home, "STATE", os.path.join(HERE, "third-installation")):
		ok(env.cli("release", "all")[0] == 0 and env.cli("hold", "agents")[0] == 0, "release all without own rows")
		starts.release_all()
	with mock.patch.object(home, "STATE", os.path.join(HERE, "other-installation")):
		ok(starts.held_all().get("why") == "theirs", "release all of one installation keeps another's hold", str(starts.held_all()))
		starts.release_all()
	# the one shared hold of an older kit, and a stop which arrives while a release runs
	store.write(starts.OLD_HOLD, {"why": "old stop"})
	starts.release_all()
	ok(not starts.held_all(), "released here")
	with mock.patch.object(home, "STATE", os.path.join(HERE, "other-installation")):
		ok(starts.held_all().get("why") == "old stop", "the shared hold of an older kit still holds the other installation", str(starts.held_all()))
	real = store.update

	def stop_meanwhile(change):
		out = real(change)
		starts.hold_all("late stop")
		return out
	starts.hold_all("first stop")
	with mock.patch.object(store, "update", stop_meanwhile):
		env.cli("release", "all")
	ok(starts.held_all().get("why") == "late stop", "a stop during the release stays", str(starts.held_all()))
	starts.release_all()
	calls()
	code, out = env.cli("agent", "brief-job", BRIEF, "--task", "7", "--provider", "claude", "--length", "short")
	seen = calls()
	ok(code == 0 and seen and seen[0][0] == ["--check", "--length", "short", "brief-job", BRIEF], "the length is passed to the launcher", out + str(seen))
	code, out = env.cli("agent", "other-job", BRIEF, "--task", "7", "--provider", "claude", "--follow-up", "--length", "long")
	ok(code == 2 and "--follow-up" in out, "a follow-up keeps its length", out)
	calls()
	mine.stop()

# ---- the wrapper ----
with Env(Q):
	settings(stub)
	n, = put(row("one", when=["file " + BRIEF]))
	decision = {"start": n, "passed": {}, "drop": {}, "tell": {}, "remind": []}

	def give():
		store.update(lambda s: agent_job.Starter.apply(s, decision))
		return store.job(store.load(), n)

	def wrapper(run=None, change=None, room=FREE):
		"""-> (exit code, the call of the launcher or None)."""
		calls_made = []

		def become(name, argv, env):
			calls_made.append((argv, env, store.job(store.load(), n)["start"]["begun"]))
		look_now = lambda state, cfg, facts, r: (change and change(), look(room))[1]
		with mock.patch.dict(os.environ, SMK_QUEUE_RUN=run or give()["run"], SMK_AGENT_JOB="old"), mock.patch.object(starts, "look_now", look_now), \
				mock.patch.object(os, "execvpe", become), mock.patch.object(sys, "stdout", open(os.devnull, "w")):
			return agent_job.run_agent(n), calls_made[0] if calls_made else None

	def again():
		r = store.job(store.load(), n)
		ok(agent_job.settle(n, r["run"], False, agent_job.NOT_NOW, 0, store.settings()[1]) and store.job(store.load(), n)["state"] == "waiting"
		   and store.job(store.load(), n)["attempt"] == 1, "nothing has begun: the row waits again")
		store.update(lambda s: store.job(s, n)["start"].update(later=None))

	for name, kw in (("another master", {"change": lambda: lock(6)}), ("no memory", {"room": {"mem_pct": 1.0}}), ("no reading", {"room": {"load": None}}),
	                 ("a condition that fails again", {"change": lambda: os.rename(BRIEF, BRIEF + ".x")})):
		code, call = wrapper(**kw)
		ok(code == agent_job.NOT_NOW and call is None, "the second check stops the start: " + name)
		lock()
		if os.path.exists(BRIEF + ".x"):
			os.rename(BRIEF + ".x", BRIEF)
		later = store.job(store.load(), n)["start"]["later"]
		again()
	ok(later["why"].startswith("waits for the file"), "and says why", str(later))
	give()
	ok(wrapper(run="smk-q-other")[1] is None, "a run that is not the row's starts nothing")
	with mock.patch.object(starts, "stopped", lambda *a: "held"):
		ok(wrapper(run=store.job(store.load(), n)["run"])[1] is None, "a hold after the check stops it too")
	def write(name, text):
		with open(name, "w", encoding="utf-8") as f:
			f.write(text)

	real_checked = agent_job._checked
	for name, during in (("the brief changed during the launcher's check", lambda: write(BRIEF, "Something else.\n")),
	                     ("switched off during the launcher's check", lambda: settings(stub, enabled=False))):
		def checked(row, provider, cfg):
			out = real_checked(row, provider, cfg)
			during()
			return out
		with mock.patch.object(agent_job, "_checked", checked):
			code, call = wrapper(run=store.job(store.load(), n)["run"])
		ok(code == agent_job.NOT_NOW and call is None, "no start: " + name, str(call and call[0]))
		write(BRIEF, "Do it.\n")
		settings(stub)
		store.update(lambda s: store.job(s, n)["start"].update(begun=None, later=None))
	settings(stub, enabled=False)
	code, call = wrapper(run=store.job(store.load(), n)["run"])
	ok(code == agent_job.NOT_NOW and call is None, "no start: agent jobs switched off after the dispatch", str(call and call[0]))
	settings(stub)
	store.update(lambda s: store.job(s, n)["start"].update(begun=None, later=None))
	calls()
	_, call = wrapper(run=store.job(store.load(), n)["run"])
	r = store.job(store.load(), n)
	ok(call and call[2] and call[2]["run"] == r["run"], "the start is noted before the launcher runs", str(call and call[2]))
	env = call[1]
	given = call[0][-1]
	ok(given != BRIEF and os.path.basename(given) == os.path.basename(BRIEF) and open(given).read() == "Do it.\n" and not os.stat(given).st_mode & 0o222,
	   "the launcher gets an unchangeable copy of the approved brief", given)
	ok(call[0] == stub["claude"] + ["one", given] and env["TASK"] == "1" and env["SMK_DETACHED"] == "one" and env["SESSION_MASTER_PID"] == str(os.getpid())
	   and not {"SMK_QUEUE_RUN", "SMK_AGENT_JOB"} & set(env), "the launcher is a detached run of the master", str(call[0]))
	ok(wrapper(run=r["run"])[1] is None, "a second time nothing starts")
	ok([bool(starts.stopped(r, {}, {"fence_token": f})) for f in (4, 5, 6)] == [True, False, True], "a claim between the check and the start stops it")
	place = service.Worker({"name": starts.PLACE, "local": True}, store.settings()[1])
	place.last_ok = 0
	place.lose()
	service.dispatch({"box": service.Worker({"name": "box", "local": True}, store.settings()[1])}, store.settings()[1])
	ok(store.job(store.load(), n)["state"] == "copying" and store.job(store.load(), n)["run"] == r["run"], "a place that does not answer, or is not in the list, does not put it back",
	   str(store.job(store.load(), n)))

	# what became of it
	def ended(entries, gone=False, code=0, dead=True, cancel=False, listens=True, run_id="r1"):
		def begun(s):
			j = store.job(s, n)
			j.update(state="running", run=r["run"], cancel=cancel, ended_ts=None)
			j["start"]["begun"] = {"run": r["run"], "at": NOW - 5, "pid": 99999999 if dead else os.getpid(), "start": "x" if dead else store.PC.lock_process_start(os.getpid()), "run_id": run_id}
			s["outbox"] = []
		store.update(begun)
		registry(*entries)
		with mock.patch.object(starts, "listens", lambda lock: listens):
			free = agent_job.settle(n, r["run"], gone, None if gone else code, 0, store.settings()[1])
		j = store.job(store.load(), n)
		return free, j["state"], j["why"], len(store.load()["outbox"])

	out = ended([], gone=True)
	ok(out[:2] == (True, "waiting") and "put back once" in out[2] and out[3] == 1, "never registered and gone without a result: put back once, told", str(out))
	out = ended([ran("one", added=NOW - 9999, run="old")], gone=True)
	ok(out[1] == "failed" and "start not confirmed" in out[2], "a run of before is not this start", str(out))
	ok(ended([], gone=True, dead=False)[:2] == (False, "running"), "the launcher still runs")
	ok(ended([ran("one", added=NOW, alive=True)], gone=True)[:2] == (False, "running"), "supervisor gone, agent alive: it stays, its run too")
	ok(ended([ran("one", added=NOW)])[:2] == (True, "done"), "ended well")
	out = ended([ran("one", status="", added=NOW, run="note")], listens=False, run_id="note")
	ok(out[1] == "reported" and "STATUS: DONE" in out[2] and out[3] == 1, "report without a status ends with a note", str(out))
	counts = store.view()["counts"]
	ok(counts["reported_24h"] == 1 and not counts["failed_24h"], "the note counts apart", str(counts))
	# a launcher that detaches returns 0 at once; its agent is registered with the process of the detached copy
	detached = {"launcher_pid": os.getpid(), "launcher_lstart": start_of(os.getpid())}
	ok(ended([ran("one", added=NOW, run="r9", alive=True, **detached)], run_id=None)[:2] == (False, "running"), "exit 0 of a detaching launcher of the settings is not a failed start")
	ok(ended([ran("one", added=NOW, run="r9", alive=True, **detached)], code=1, run_id=None)[1] == "failed", "another exit code still is")
	with mock.patch.object(store.PC, "terminate") as kill:
		later = ran("one", added=NOW + 600, run="zz", alive=True, **detached)
		out = ended([later], cancel=True)
		ok(not kill.called and out[1] == "cancelled" and "nothing was ended" in str(out[2]), "a cancel does not end a later run of the same name", str((out, kill.call_args_list)))
		ended([ran("one", added=NOW, run="r1", alive=True, **detached)], cancel=True)
		ok(kill.called, "it ends the run that the start named")
		# a process is ended only when run id, process id and start time are those the queue saw
		kill.reset_mock()
		out = ended([ran("one", added=NOW + 600, run="zz", alive=True, **detached)], cancel=True, run_id=None)
		ok(not kill.called and out[1] == "cancelled", "a run registered after the launcher ended is not the start's", str((out, kill.call_args_list)))
		# a launcher of the settings names no run id: nothing is ended, whenever the run registered, and the row keeps saying why
		def at_end(entry, cancel):
			ended([], dead=True, run_id=None)	# sets the start; the launcher ends at NOW
			store.update(lambda s: store.job(s, n).update(state="running", cancel=cancel))
			registry(entry)
			agent_job.settle(n, r["run"], False, 0, 0, store.settings()[1], NOW)
			return store.job(store.load(), n)

		for gap in (1, 2):
			manual = ran("one", added=NOW + gap, run="manual", alive=True, **detached)
			now = at_end(manual, True)
			ok(not kill.called and now["state"] == "cancelled" and "nothing was ended" in str(now["why"]), "%d s after the launcher ended: not ended, said" % gap, str(now))
			now = at_end(manual, False)
			ok(now["state"] == "failed" and "not confirmed" in str(now["why"]), "%d s after the launcher ended: not the start's run" % gap, str(now))
		now = at_end(ran("one", added=NOW, run="r9", alive=True, **detached), True)
		ok(not kill.called and now["state"] == "running" and "nothing was ended" in str(now["why"]), "no run id: a run first seen at the cancel is not ended", str(now))
		registry(ran("one", added=NOW, run="r9"))
		agent_job.settle(n, r["run"], False, 0, 0, store.settings()[1], NOW)
		now = store.job(store.load(), n)
		ok(now["state"] == "cancelled" and "nothing was ended" in str(now["why"]), "the explanation stays when the agent has ended", str(now))
		first = ran("one", added=NOW, run="r9", alive=True, **detached)
		ended([first], run_id=None)

		def again(entry, cancel):
			store.update(lambda s: store.job(s, n).update(cancel=cancel))
			registry(entry)
			agent_job.settle(n, r["run"], False, 0, 0, store.settings()[1])
			return store.job(store.load(), n)

		kill.reset_mock()
		with mock.patch.object(agent_job.identity, "identity_state", lambda *a: "alive"):
			now = again(first, True)
			ok(not kill.called and "nothing was ended" in str(now["why"]), "no run id: a run seen before the cancel is not ended", str(now))
		first = ran("one", added=NOW, run="r1", alive=True, **detached)
		ended([first])
		other = dict(first, run_id="zz", launcher_pid=os.getppid())
		with mock.patch.object(agent_job.identity, "identity_state", lambda *a: "alive"):
			now = again(other, True)
			ok(not kill.called and "nothing was ended" in str(now["why"]), "same start time, other run id and pid: nothing is ended, and it says so", str(now))
			kill.reset_mock()
			now = again(dict(first, launcher_pid=os.getppid(), worker_pid=None), True)
			ok(not kill.called, "same run id, a pid not seen before the cancel: nothing is ended", str(kill.call_args_list))
			kill.reset_mock()
			again(dict(first, launcher_lstart="other", worker_pid=None), True)
			ok(not kill.called, "same run id and pid, another start time: nothing is ended", str(kill.call_args_list))
			kill.reset_mock()
			now = again(first, True)
			ok(kill.called and "spared" not in now["start"]["begun"], "the run as seen is ended", str(now))
			kill.reset_mock()
		ended([first], run_id=None)
		now = again(ran("one", added=NOW + 1, run="zz", alive=True, launcher_pid=os.getppid(), launcher_lstart="other"), False)
		ok(now["state"] == "failed" and "later run" in str(now["why"]), "a later live run does not keep the job of a seen detached run going", str(now))
	ok(ended([ran("one", added=NOW, run="r2", report="QUESTIONS: a?")], run_id="r2")[1:] == ("failed", store.job(store.load(), n)["why"], 0), "asking: failed, the listener tells")
	ok(ended([ran("one", added=NOW, run="r2", report="QUESTIONS: a?")], listens=False)[3] == 1, "without a listener the queue tells")
	ok(ended([ran("one", added=NOW)], cancel=True)[1] == "cancelled", "cancelled")
	store.action("retry", n)
	registry(ran("one", added=NOW))
	ok(decided()["start"] == n or "by hand" in str(decided()), "retry")
	ok(store.job(store.load(), n)["start"]["begun"] is None and store.job(store.load(), n)["start"]["run_seen"] == "r1" and decided()["start"] == n,
	   "a retry forgets the start that was made", str(decided()))
	refuse = file("refuse.md", "exit 2")
	store.update(lambda s: store.job(s, n)["start"].update(brief=refuse, sha=starts.sha_of(refuse)))
	registry()
	ok(wrapper()[1] is None and "the reason" in store.job(store.load(), n)["start"]["held"]["why"] and "the reason" in store.load()["outbox"][-1]["text"],
	   "the launcher refuses at the start: held, told once")

# ---- reminders and posts ----
with Env(Q):
	agent_job._hand_in(agent_job._row("next", "Look", 3, {"when": [], "text": "Look at it"}))
	lock(6)
	out = decided()
	ok(out["remind"] == [1], "a reminder needs no old master and no room", str(decided(room={"load": 99.0})))
	store.update(lambda s: agent_job.Starter.apply(s, out))
	real, broken = store.update, []

	def crash(change):
		if not broken:
			broken.append(1)
			raise OSError("crash")
		return real(change)
	with mock.patch.object(store, "update", crash):
		try:
			agent_job.deliver()
			ok(False, "the crash")
		except OSError:
			ok(len(store.load()["outbox"]) == 1, "posted, not saved")
		agent_job.deliver()
	posts = [p["text"] for p in inbox.read_inbox(wait=2)[0]]
	ok(posts == ["REMINDER of queue job 1 (T3): Look at it"] and not store.load()["outbox"], "a crash between post and save: posted once", str(posts))
	ok(store.job(store.load(), 1)["state"] == "done", "the reminder is done")
	lock(6, 99999999)
	store.update(lambda s: agent_job.tell(s, "later"))
	agent_job.deliver()
	ok(len(store.load()["outbox"]) == 1, "without a live master the post waits")
	lock(6)
	other = dict(agent_job._row("next", "Theirs", 3, {"when": [], "text": "Theirs"}), id=2, state="done", state_dir=os.path.join(HERE, "other-installation"))
	store.update(lambda s: (s["jobs"].append(other), s.update(outbox=[{"key": "r2", "text": "REMINDER of queue job 2: theirs"},
	                                                                  {"key": "r9", "text": "queue job 99 (gone) failed"}])))
	inbox.read_inbox(wait=1)
	agent_job.deliver()
	agent_job.deliver()
	said = [p["text"] for p in inbox.read_inbox(wait=2)[0] if "theirs" in p["text"] or "99" in p["text"]]
	ok([p["key"] for p in store.load()["outbox"]] == ["r2", "r9"] and said == ["Kept, its installation is unknown (the job is gone): queue job 99 (gone) failed"],
	   "a reminder of another installation waits; a post of a job which is gone is kept and reported once", str((said, store.load()["outbox"])))

# ---- the look of the service, and a missing reading ----
with Env(Q):
	put(row("one"))
	starter, wall = agent_job.Starter(), [NOW]
	with mock.patch.object(starts.time, "time", lambda: wall[0]), mock.patch.object(starts, "readings", lambda *a: dict(FREE, mem_pct=None)):
		told = []
		for wall[0] in (NOW, NOW + 300, NOW + 601, NOW + 700):
			told.append(starter.look(True).get("blind"))
	ok(told[0] is told[1] is told[3] is None and told[2] == "queue: no agent job starts: memory cannot be read for 10 minutes", "a reading missing for 10 minutes: told once", str(told))
	ok(starts.section(store.load())["rows"][0]["why"] == "memory cannot be read", "the list says it")
	starter.look(False)
	ok("switched off" in starts.section(store.load())["rows"][0]["why"], "switched off: the list says it")

# ---- keeping: a job that a row waits for ----
with Env(Q):
	put(row("one"), row("two", when=["job 1"]))
	store.update(lambda s: store.finish(store.job(s, 1), "done", 0))
	store.update(lambda s: store.tidy(s, dict(store.DEFAULTS, keep_jobs=0)))
	ok(store.job(store.load(), 1), "a finished job that a row names is kept")
	view = store.view()
	ok([r["id"] for r in view["agents"]["rows"]] == [2] and view["counts"]["waiting"] == 0 and view["jobs"][0]["allowed"] == [starts.PLACE], "the view", str(view["agents"]))
	ok(starts.followers(store.load(), "one") == [2], "who waits for an agent")

# ---- the word "stop" holds nothing ----
from smk.hooks import common, prompt as hook  # noqa: E402

with Env(Q):
	number, = put(row("one"))
	with mock.patch.object(common, "_read_hook_json", lambda: {"session_id": "s", "prompt": "stop", "hook_event_name": "UserPromptSubmit"}), \
	     mock.patch.object(common, "_context_hook", lambda *a, **kw: None), mock.patch.object(processes, "session_pid", os.getpid), \
	     mock.patch.object(common, "guard_reasons", lambda d: None):
		hook.prompt_hook()
	inbox.post("bob", "stop all agents")
	with mock.patch.object(starts, "look_now", lambda *a: look()):
		agent_job.Starter().look(True)
	ok(not starts.held_all() and decided()["start"] == number, "a message and a post with the word leave the queue running", str(starts.held_all()))

# ---- what the claim, the listener and the task loop say ----
from smk.jobqueue import cli as queue_cli  # noqa: E402
with Env(Q):
	ok(queue_cli.claim_line() is None, "claim: nothing waits, no line")
	put(row("one"), row("two", when=["agent one"]), dict(row("n"), kind="next"))
	ok(queue_cli.claim_line() == "queue: 2 agents and 1 reminders wait (`queue status --agents`)", "claim: what waits", str(queue_cli.claim_line()))
	lock(6)
	ok("2 need your release" in queue_cli.claim_line(), "claim: a new master must release them", queue_cli.claim_line())

	def stopped(*args, **kw):
		entry = ran(*args, **kw)
		registry(entry)
		return starts.stopped_by(entry)
	ok(stopped("one", "STATUS: FAILED tests", run="f1") == "\n  stopped in the queue: 2", "the listener names the rows a failed run stops")
	ok(stopped("one", "working", rc=1, run="f2") == "\n  stopped in the queue: 2", "and those of a run that is gone")
	watch = listening.Watch(False)
	watch.stopped_by = starts.stopped_by
	texts = [t for part in watch.events({"seen": []}) for t, _keys in part]
	ok(any("stopped in the queue: 2" in t for t in texts), "the report of the ended run carries that line", str(texts))
	ok(stopped("one", run="r9") == "" and stopped("other", "STATUS: FAILED x") == "", "no line without such rows")
	import importlib.util
	spec = importlib.util.spec_from_file_location("queue_task_progress", os.path.join(ROOT, "examples", "plugins", "task_progress.py"))
	progress = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(progress)
	ok(progress._busy_tasks([], HERE) == {1}, "a task with a waiting agent job is not free", str(progress._busy_tasks([], HERE)))
	store.update(lambda s: [store.finish(j, "done", 0) for j in s["jobs"]] and None)
	ok(progress._busy_tasks([], HERE) == set(), "with ended jobs it is")

# ---- ordinary jobs of the kinds "agent" and "next": no start object ----
with Env(Q) as env:
	def plain(kind, state="waiting"):
		def add(s):
			r = dict(row("x"), id=s["next"], kind=kind, state=state, agent="x", argv=["echo", "hi"])
			del r["start"]
			s["next"] += 1
			s["jobs"].append(r)
			return r["id"]
		return store.update(add)

	def none_raises(what, call):
		try:
			call()
			ok(True, what)
		except Exception as ex:
			ok(False, what, "%s: %s" % (type(ex).__name__, ex))

	numbers = [plain("agent"), plain("next"), plain("agent", "running"), plain("agent", "done")]
	mine, = put(row("one"))
	none_raises("the list of agent rows", lambda: ok([r["id"] for r in starts.section(store.load())["rows"]] == [mine], "only the kit's rows are listed"))
	none_raises("the look", lambda: ok(list(decided()["why"]) in ([], [mine]), "only the kit's rows are looked at"))
	none_raises("the readings", lambda: starts.readings(store.load()))
	none_raises("conditions", lambda: [starts.condition(ref, row(number=50), starts.Facts(store.load())) for ref in ("agent x", "job %d" % numbers[3])])
	none_raises("followers", lambda: starts.followers(store.load(), "x"))
	none_raises("a hand-in beside them", lambda: put(row("two")))
	none_raises("the claim line", lambda: ok("2 agents and 0 reminders" in Q.cli.claim_line(), "they are not counted"))
	none_raises("the owner of a run", lambda: ok(not any(starts.owns(j, ran("x")) for j in store.load()["jobs"]), "they own no run"))
	none_raises("a hold only when an agent row waits", lambda: starts.hold_all("x", only_waiting=True))
	with mock.patch.object(processes, "session_pid", lambda *a: os.getpid()):
		none_raises("release all", lambda: agent_job.release("all"))
		code, out = env.cli("release", str(numbers[0]))
		ok(code == 2 and "is not held" in out, "an ordinary job which is not held is not released", out)

# ---- queue hold and release of an ordinary job: no master is needed, the job keeps its place ----
with Env(Q) as env:
	a, = put(row("one"))
	store.update(lambda s: (store.job(s, a).pop("start"), store.job(s, a).update(argv=["echo", "hi"])) and None)
	before = {k: store.job(store.load(), a)[k] for k in ("priority", "waiting_since")}
	code, out = env.cli("hold", str(a))
	ok(code == 0 and store.job(store.load(), a).get("hold") is True, "a waiting command job is held", out)
	code, out = env.cli("release", str(a))
	got = store.job(store.load(), a)
	ok(code == 0 and not got.get("hold") and {k: got[k] for k in before} == before, "release gives it back its place", out)
	env.cli("hold", str(a))
	env.cli("cancel", str(a))
	code, out = env.cli("release", str(a))
	ok(code == 2 and "does not wait" in out, "an ended job is not released", out)
	env.cli("retry", str(a))
	ok(not store.job(store.load(), a).get("hold"), "a retried job is not held any more", out)

# ---- a queue service of 15.5.1: it plans every waiting job, and knows no queue finish and no order by hand ----
with Env(Q) as env:
	a, = put(row("one"))
	n = agent_job._hand_in(agent_job._row("next", "look", None, {"when": [], "text": "look"}))
	rows = plan.machines([env.local("box")], store.load(), {"box": {"ok": True, "load1": 0.0}}, store.DEFAULTS)
	ok(all(plan.refused(store.job(store.load(), i), rows) for i in (a, n)), "no machine takes a row of the agents, also for an older planner")

	def add(s):
		j = dict(row("x"), id=s["next"], kind=None, state="running", machine="box")
		del j["start"]
		s["next"] += 1
		s["jobs"].append(j)
		return j["id"]
	running_job = store.update(add)
	held = store.lock_service()
	store.write("service.json", {"pid": os.getpid(), "project": home.PROJECT})
	with mock.patch.object(processes, "session_pid", lambda *a: os.getpid()):
		for what, args in (("an agent job", ("agent", "two", BRIEF, "--task", "1")), ("a reminder", ("next", "look", "--when", "date 2030-01-01")),
		                   ("queue finish", ("finish", str(running_job), "0")), ("a move", ("move", str(n), "up"))):
			code, out = env.cli(*args)
			ok(code == 2 and "queue stop" in out and "earlier version" in out, "an older service: %s is refused" % what, out)
		store.write("service.json", {"pid": os.getpid(), "project": home.PROJECT, "version": "15.6.0"})
		code, out = env.cli("finish", str(running_job), "0")
		ok(code == 0, "the present service: queue finish", out)
		code, out = env.cli("next", "look", "--when", "date 2030-01-01")
		ok(code == 0, "the present service: a reminder", out)
	store.PC.lock_un(held)
	held.close()

# ---- rows of an earlier queue named their place "agents" ----
with Env(Q):
	store.write("queue.json", {"id": "o", "next": 3, "paused": False, "paused_machines": [], "jobs": [
		{"id": 1, "start": {}, "only": ["agents"], "machine": "agents"}, {"id": 2, "only": ["agents"], "machine": "agents"}]})
	got = [(j["only"], j["machine"]) for j in store.load()["jobs"]]
	ok(got == [([starts.PLACE], starts.PLACE), (["agents"], "agents")], "old agent rows are read, a job for a machine stays", str(got))
	ok(starts.PLACE.startswith("@"), "the place has a name of its own", starts.PLACE)

# ---- a launcher of the settings that has ended: its run is this start's; a retry starts no second copy ----
PLANTED = file("planted.py", """import json, sys, time
procs, entry = sys.argv[1], json.loads(sys.stdin.readline())
with open(procs, "w") as f:
	json.dump([entry], f)
""")
with Env(Q):
	for provider in ("claude", "gpt"):
		for status, rc, want in (("STATUS: DONE", 0, "done"), ("STATUS: FAILED no", 1, "failed")):
			settings(launchers={provider: [sys.executable, "-I", PLANTED]})
			n = put(row(providers=[provider]))[0]
			launcher = subprocess.Popen([sys.executable, "-I", PLANTED, running.PROCS], stdin=subprocess.PIPE, text=True)
			begun = {"run": "q", "at": time.time(), "pid": launcher.pid, "start": start_of(launcher.pid), "provider": provider, "run_id": None}
			store.update(lambda s: store.job(s, n).update(state="running", machine=starts.PLACE, run="q"))
			store.update(lambda s: store.job(s, n)["start"].update(begun=begun))
			# as the launchers leave it: the launcher's process id is cleared, its start stays, the worker was a child of it
			entry = ran("one", status=status, rc=rc, added=time.time(), launcher_pid=None, launcher_lstart=begun["start"], provider=provider, run="%s-%d" % (provider, rc))
			launcher.communicate(json.dumps(entry) + "\n")
			starts.agent_asks._procs[0] = None
			with mock.patch.object(starts, "listens", lambda lock: True):
				agent_job.settle(n, "q", False, launcher.returncode, 0, store.settings()[1])
			now = store.job(store.load(), n)
			ok(now["state"] == want and "not confirmed" not in str(now["why"]), "%s: a launcher that has ended: %s" % (provider, want), str(now))
	# rows that were already called not confirmed although the agent ran or runs
	for alive in (False, True):
		n = put(row())[0]
		begun = {"run": "q", "at": NOW - 5, "pid": 4242, "start": "x", "run_id": None}
		store.update(lambda s: store.job(s, n)["start"].update(begun=begun))
		store.update(lambda s: store.finish(store.job(s, n), "failed", 0, "start not confirmed: the launcher ended before the agent was registered"))
		registry(ran("one", added=NOW, alive=alive))
		try:
			said_ = store.action("retry", n)
		except ValueError as ex:
			said_ = str(ex)
		ok(store.job(store.load(), n)["state"] == "failed", "no retry of an agent that %s" % ("runs" if alive else "ran"), said_)
		store.update(lambda s: store.finish(store.job(s, n), "cancelled"))
	for state, why, entries, again in (("done", None, [ran("one", added=NOW)], False), ("failed", "asks", [ran("one", added=NOW, alive=True)], False),
	                                   ("failed", "start not confirmed: x", [], True), ("failed", "asks", [ran("one", added=NOW)], True)):
		n = put(row())[0]
		store.update(lambda s: store.job(s, n)["start"].update(begun={"run": "q", "at": NOW - 5, "pid": 4242, "start": "x", "run_id": None}))
		store.update(lambda s: store.finish(store.job(s, n), state, 0, why))
		registry(*entries)
		try:
			store.action("retry", n)
		except ValueError:
			pass
		ok((store.job(store.load(), n)["state"] == "waiting") == again, "retry of a %s row, %d run(s), %s: %s" % (state, len(entries), why, again))
		store.update(lambda s: store.finish(store.job(s, n), "cancelled"))

# ---- a cancel while the queue's own launcher runs in the foreground, without a run id ----
with Env(Q) as env:
	stub = [sys.executable, "-I", file("foreground.py", "import time\nprint('up', flush=True)\ntime.sleep(60)\n")]
	settings(launchers={"claude": stub})
	for by_hand in (False, True):
		n = put(row())[0]
		run = "smk-q-fore-%d" % n
		place = service.Worker({"name": starts.PLACE, "local": True, "work": env.folder("work")}, store.settings()[1])
		place.link.open()
		beside = subprocess.Popen(stub + ["one"], stdout=subprocess.DEVNULL, start_new_session=True)
		try:
			place.link.call("start", run=run, files=[], links=[], argv=stub + ["one"], env=dict(os.environ), marks={}, minutes=1, cwd=HERE, grace=5, background=None)
			fx.wait_text(place.link, run)
			with open(os.path.join(env.folder("work"), "jobs", run, "pgid")) as f:
				pid = int(f.read())
			begun = {"run": run, "at": time.time() - 1, "pid": pid, "start": start_of(pid), "provider": "claude", "run_id": None}
			store.update(lambda s: store.job(s, n).update(state="running", machine=starts.PLACE, run=run))
			store.update(lambda s: store.job(s, n)["start"].update(begun=begun))
			entries = [ran("one", added=time.time(), run="own", launcher_pid=pid, launcher_lstart=begun["start"])]
			if by_hand:	# the record of the name is that of the run beside it
				entries = [ran("one", added=time.time() + 600, run="hand", alive=True, worker_pid=beside.pid, worker_lstart=start_of(beside.pid))]
			registry(*entries)
			env.cli("cancel", str(n))
			starts.agent_asks._procs[0] = None
			place.follow(store.job(store.load(), n))	# sends the cancel
			if store.job(store.load(), n)["state"] == "running":
				fx.wait_run(place.link, run)
				starts.agent_asks._procs[0] = None
				place.follow(store.job(store.load(), n))
			now = store.job(store.load(), n)
			what = "another run holds the record" if by_hand else "own record"
			ok(fx.gone(pid) and now["state"] == "cancelled", "%s: the foreground launcher is ended, the row cancelled" % what, str(now))
			ok("which the queue started itself, was ended" in str(now["why"]) and "nothing was ended" not in str(now["why"]), "%s: the row gives the reason" % what, str(now["why"]))
			ok(beside.poll() is None, "%s: a process of the same job name beside it is not touched" % what)
		finally:
			beside.kill()
			beside.wait()
			place.link.close()

# ---- a review queued by an older kit with a smaller window and no reason still starts ----
with Env(Q):
	settings(launchers={"claude": [sys.executable, "-I", "none.py"]})
	lock()
	registry()
	for kind, reason in (("review", True), ("code", False)):
		n = put(row())[0]
		store.update(lambda s: store.job(s, n).update(state="copying", machine=starts.PLACE, run="q"))
		store.update(lambda s: store.job(s, n)["start"]["options"].update({"kind": kind, "context-limit": "200000"}))
		got = []
		with mock.patch.dict(os.environ, SMK_QUEUE_RUN="q"), mock.patch.object(starts, "look_now", lambda *a: look()), \
				mock.patch.object(agent_job, "_checked", lambda *a: (0, "")), mock.patch.object(os, "execvpe", lambda name, argv, env: got.append(argv)), \
				mock.patch.object(sys, "stdout", open(os.devnull, "w")):
			agent_job.run_agent(n)
		ok(got and ("--context-reason" in got[0]) == reason, "a reason is given for an old row of kind %s: %s" % (kind, reason), str(got))
		store.update(lambda s: store.job(s, n).update(state="done"))
	# `max` asks for no smaller window: no reason goes to the launcher, which may not know the option
	for limit, given in (("max", False), ("max", True), ("max-window", False)):
		n = put(row())[0]
		store.update(lambda s: store.job(s, n).update(state="copying", machine=starts.PLACE, run="q"))
		store.update(lambda s: store.job(s, n)["start"]["options"].update(
			dict({"kind": "review", "context-limit": limit}, **({"context-reason": "a reason which the caller gave anyway"} if given else {}))))
		got = []
		with mock.patch.dict(os.environ, SMK_QUEUE_RUN="q"), mock.patch.object(starts, "look_now", lambda *a: look()), \
				mock.patch.object(agent_job, "_checked", lambda r, *a: (2, "unrecognized arguments: --context-reason") if "context-reason" in r["start"]["options"] else (0, "")), \
				mock.patch.object(os, "execvpe", lambda name, argv, env: got.append(argv)), mock.patch.object(sys, "stdout", open(os.devnull, "w")):
			agent_job.run_agent(n)
		ok(got and "--context-reason" not in got[0], "no reason with --context-limit %s (given: %s)" % (limit, given), str(got))
		store.update(lambda s: store.job(s, n).update(state="done"))
	# the row names no kind: the launcher alone knows from the brief or the record that it is a review
	from smk.base.flat import submod
	try:
		submod("agent_context").review_limit("claude", "opus", 160000)
		refusal = ""
	except Exception as ex:
		refusal = str(ex)
	for old, follow in ((True, False), (True, True), (False, True)):
		n = put(row(follow_up=follow, **({} if old else {"reason_asked": True})))[0]
		store.update(lambda s: store.job(s, n).update(state="copying", machine=starts.PLACE, run="q"))
		store.update(lambda s: store.job(s, n)["start"]["options"].update({"context-limit": "160000"}))
		got = []
		with mock.patch.dict(os.environ, SMK_QUEUE_RUN="q"), mock.patch.object(starts, "look_now", lambda *a: look()), \
				mock.patch.object(agent_job, "_checked", lambda r, *a: (0, "") if "context-reason" in r["start"]["options"] else (2, refusal)), \
				mock.patch.object(os, "execvpe", lambda name, argv, env: got.append(argv)), mock.patch.object(sys, "stdout", open(os.devnull, "w")):
			agent_job.run_agent(n)
		held = store.job(store.load(), n)["start"]["held"]
		ok(bool(got) == old and bool(held) != old, "an inherited review, old row %s, follow-up %s: started %s" % (old, follow, old), str((got, held)))
		store.update(lambda s: store.job(s, n).update(state="done"))

# ---- a launcher of the settings that takes over SMK_QUEUE_RUN_ID: cancel ends its detached run, and no other ----
# the launcher returns at once. Its detached run is started by the test, as its own child in a session of its own: the signal
# guard (guard_signals.py) lets a test end only its children
TAKES = file("takes.py", """import os, sys
print(os.environ.get("SMK_QUEUE_RUN_ID", "") if sys.argv[1] == "take" else "")
""")
with Env(Q):
	for take in (True, False):
		settings(launchers={"claude": [sys.executable, "-I", TAKES]})
		lock()
		registry()
		n = put(row())[0]
		store.update(lambda s: store.job(s, n).update(state="copying", machine=starts.PLACE, run="q"))
		got = []
		with mock.patch.dict(os.environ, SMK_QUEUE_RUN="q", SMK_QUEUE_RUN_ID="inherited"), mock.patch.object(starts, "look_now", lambda *a: look()), \
				mock.patch.object(agent_job, "_checked", lambda *a: (0, "")), mock.patch.object(os, "execvpe", lambda name, argv, env: got.append((argv, env))), \
				mock.patch.object(sys, "stdout", open(os.devnull, "w")):
			agent_job.run_agent(n)
		argv, env = got[0]
		offer = env.get("SMK_QUEUE_RUN_ID")
		ok(offer and offer != "inherited" and "--run-id" not in argv, "a launcher of the settings is handed a fresh run id in the environment", str((offer, argv)))
		ok("SMK_QUEUE_RUN_ID" not in agent_job._environment(store.job(store.load(), n)), "its --check is handed none")
		out = subprocess.run([sys.executable, "-I", TAKES, "take" if take else "ignore"], env=env, stdout=subprocess.PIPE, text=True, check=True).stdout.split()
		copy = subprocess.Popen([sys.executable, "-I", "-c", "import time\ntime.sleep(60)"], start_new_session=True)
		threading.Thread(target=copy.wait, daemon=True).start()	# reaped at once, as a detached run is
		child = copy.pid
		registry(ran("one", added=time.time(), run=out[0] if out else "own", launcher_pid=child, launcher_lstart=start_of(child)))
		try:
			def settled():
				starts.agent_asks._procs[0] = None
				with mock.patch.object(starts, "listens", lambda lock: True):
					agent_job.settle(n, "q", False, 0, 0, store.settings()[1])
				return store.job(store.load(), n)
			now = settled()
			ok(now["state"] == "running", "the detached run is the job's", str(now))
			store.update(lambda s: store.job(s, n).update(cancel=True))
			now = settled()
			if take:
				ok(fx.gone(child), "cancel ends the detached run that took the run id", str(now))
				ok(settled()["state"] == "cancelled", "and the row is cancelled", str(store.job(store.load(), n)))
			else:
				ok(not fx.gone(child, 1) and "nothing was ended" in str(now["why"]), "a launcher that ignores the variable: as before, nothing ended", str(now))
		finally:
			copy.kill()
			copy.wait()
			store.update(lambda s: store.finish(store.job(s, n), "cancelled"))

# ---- the three parts of the check for a handed run id: run id, process id, start time ----
with Env(Q):
	real = subprocess.Popen([sys.executable, "-I", "-c", "import time\ntime.sleep(60)"])
	try:
		pid, at = real.pid, start_of(real.pid)
		def check(seen="o", entry_run="o", offer="o", epid=pid, estart=at, procs=((pid, at),)):
			begun = {"run_id": None, "offer": offer, "seen": seen, "procs": [list(p) for p in procs]}
			return agent_job._killable(begun, {"run_id": entry_run, "launcher_pid": epid, "launcher_lstart": estart})
		ok(check() == pid, "handed run id, seen process and start time: ended")
		ok(check(entry_run="hand") is None, "another run id in the record: not ended")
		ok(check(seen="hand", entry_run="hand") is None, "a run of the same name that the queue saw first, without the handed id: not ended")
		ok(check(offer=None) is None, "no run id handed: not ended")
		ok(check(procs=((pid + 1, at),)) is None, "another process id: not ended")
		ok(check(procs=((pid, "other"),)) is None, "another start time: not ended")
		ok(check(estart="other", procs=((pid, "other"),)) is None, "a process id taken by a later process: not ended")
	finally:
		real.kill()
		real.wait()
	# a cancel before the run was ever seen: a later run of the name whose launcher got the same process id is not ended
	for kind in ("run_id", "offer"):
		later = subprocess.Popen([sys.executable, "-I", "-c", "import time\ntime.sleep(60)"])
		try:
			n = put(row())[0]
			begun = {"run": "q", "at": time.time() - 100, "pid": later.pid, "start": "of the process before", "run_id": None, kind: "requested"}
			store.update(lambda s: store.job(s, n).update(state="running", machine=starts.PLACE, run="q", cancel=True))
			store.update(lambda s: store.job(s, n)["start"].update(begun=begun))
			registry(ran("one", added=time.time(), run="later", launcher_pid=later.pid, launcher_lstart=start_of(later.pid)))
			with mock.patch.object(agent_job.PC, "terminate") as sent_, mock.patch.object(starts, "listens", lambda lock: True):
				for _ in range(2):
					starts.agent_asks._procs[0] = None
					agent_job.settle(n, "q", False, 0, 0, store.settings()[1])
			now = store.job(store.load(), n)
			ok(not sent_.called and "nothing was ended" in str(now["why"]), "%s: a later run at the same process id is spared" % kind, str(now))
			store.update(lambda s: store.finish(store.job(s, n), "cancelled"))
		finally:
			later.kill()
			later.wait()
	r = row("one", number=1, begun={"run": "q", "at": NOW - 5, "pid": 4242, "start": "x", "run_id": None, "offer": "o"})
	ok(starts.owns(dict(r, ended_ts=None), ran("one", added=NOW - 60, run="o", launcher_pid=5555)), "the run that took the handed id is the start's")
	ok(not starts.owns(dict(r, ended_ts=None), ran("one", added=NOW, run="h", launcher_pid=5555)), "a manual run beside it is not")

# ---- whose run is it: the one that this very launch began ----
with Env(Q):
	def began(**more):
		r = row("one", number=1, begun=dict({"run": "q", "at": NOW - 5, "pid": 4242, "start": "x"}, **more))
		return dict(r, ended_ts=None)
	kit = began(run_id="r1")
	by_hand = ran("one", added=NOW, run="h", launcher_pid=5555, launcher_lstart="y")
	ok(not starts.owns(kit, by_hand) and not starts.owns(began(), by_hand), "a manual launcher of the same name is not this start")
	ok(not starts.owns(kit, ran("one", added=NOW, run="h")), "nor its ended run")
	ok(not starts.owns(began(), ran("one", added=NOW, alive=True)), "nor a manual worker after a launcher of the settings")
	ok(starts.owns(began(), ran("one", added=NOW, worker_pid=4242)), "without a run id the pid of the start shows the own run")
	ok(starts.owns(kit, ran("one", added=NOW - 60, run="r1")), "the clock moved back before the registration: the run id wins")
	ok(starts.owns(kit, ran("one", added=NOW, run="r1")) and starts.owns(began(), ran("one", added=NOW, run="h", launcher_pid=4242)), "the start's own run is")
	follow = ran("one", added=NOW, run="f", followup_from="r1")
	ok(not starts.owns(kit, follow), "a follow-up of a run that never was is not")
	with mock.patch.object(starts.submod("agent_run"), "_history_contains", lambda run: run == "r1"):
		ok(starts.owns(kit, follow), "a follow-up that the start's launcher ran itself is")
	cfg = store.agent_settings()
	argv = agent_job._command(kit, "claude", cfg)
	ok(argv[-4:] == ["--run-id", "r1", "one", BRIEF], "the kit's launcher gets the run id", str(argv))
	ok("--run-id" not in agent_job._command(kit, "claude", dict(cfg, launchers={"claude": ["x"]})), "a launcher of the settings does not")

# ---- reviews: only the providers ticked "Use for reviews" ----
from smk.agents import registry as agent_registry, reviewers  # noqa: E402
with Env(Q):
	lock()
	settings()
	with mock.patch.dict(home.CONFIG, {"reviews": {"prefer_codex": True}}), mock.patch.object(reviewers, "enabled", lambda *a: ["claude", "gpt"]), \
			mock.patch.object(home.P.get_provider("gpt"), "agent_executable", lambda name: name), \
			mock.patch.object(agent_job, "_master", lambda: {"fence_token": 5}), mock.patch.object(agent_job, "_ready", store.agent_settings), \
			mock.patch.object(agent_job, "_checked", lambda *a: (0, "")), mock.patch.object(agent_registry, "project_for_tasks", lambda tasks: "home"):
		review = row("rv", options={"kind": "review"})
		found = starts.blocked(review, starts.Facts(store.load()), store.agent_settings(), look(FREE))
		ok(found and found[0] == "wait" and "Use for reviews" in found[1], "a queued review of a provider not ticked waits with that reason", str(found))
		ok(starts.review_block(row("code", options={"kind": "code"})["start"], "claude") is None, "another kind is not held")

		def hand(job, *more):
			err = io.StringIO()
			with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
				agent_job.hand_in([job, BRIEF, "--task", "1", *more])
			return next(j["start"] for j in store.load()["jobs"] if j.get("start", {}).get("job") == job), err.getvalue()

		start, _ = hand("t1-rv", "--kind", "review")
		ok(start["providers"] == ["gpt"] and start.get("review"), "without --provider a review is queued for a ticked one", str(start))
		for more in (("--provider", "claude"), ("--model", "claude-sonnet-5-6")):
			try:
				hand("t1-rv2", "--kind", "review", *more)
				ok(False, "another provider or model is refused", str(more))
			except ValueError as ex:
				ok("Use for reviews" in str(ex), "another provider or model is refused", str(ex))
		record = {"agent": "t1-old", "job_kind": "review", "agent_run": {"provider": "gpt"}}
		with mock.patch.object(reviewers, "reviewers", lambda *a, **k: ["claude", "gpt"]), mock.patch.object(home.P.get_provider("claude"), "agent_executable", lambda name: name), \
				mock.patch.object(agent_job.agent_asks, "rows", lambda: [record]):
			start, _ = hand("t1-old", "--follow-up")
			ok(start["providers"] == ["gpt"], "a follow-up review goes on with the provider of its saved session", str(start["providers"]))
		start, err = hand("t1-gate", "--kind", "code")
		ok(not start.get("review") and "use --kind review" in err, "a job that sounds like a review gets a warning, no refusal", err)

print("FAILS: %d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
