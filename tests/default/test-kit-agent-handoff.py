#!/usr/bin/env python3
"""Agent handoff at the context limit: limits per model and provider (providers.agent_limits), the messages of context-cap-hook.py,
the HANDOFF state in the registry and the task loop, and `master.py brief JOB --continue`.
Usage: python3 test-kit-agent-handoff.py [KIT_PROJECT_ROOT]"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
	sys.argv = [sys.argv[0]] + sys.argv[2:]
KIT = os.path.join(ROOT, "session-master-kit")
JOB = "t1-job-20261215"
OPUS, HAIKU = "claude-opus-5-5", "claude-haiku-4-5"


def load(name, path):
	"""Import the module file PATH as NAME."""
	return tkit.load_path(name, path, register=True)


P = load("handoff_providers", tkit.kit_path("providers", folder=KIT))


class Limits(unittest.TestCase):
	"""providers.agent_limits: default, priorities, small windows and bad values."""
	def lim(self, cap=None, model=OPUS, provider="claude", settings=None):
		"""agent_limits with `context_cap` CAP."""
		return P.agent_limits({} if cap is None else {"context_cap": cap}, provider, model, settings or {})

	def test_default_and_strong_factor(self):
		"""150000 tokens and 1.5 without a setting, also without a model; one sub-agent limit per provider for every model and tier."""
		self.assertEqual(self.lim(), (150000, 1.5))
		self.assertEqual(self.lim(model=None), (150000, 1.5))
		self.assertEqual(self.lim(model="claude-fable-5-1"), (150000, 1.5))
		self.assertEqual(self.lim(model="gpt-5", provider="gpt")[0], 150000)

	def test_priority(self):
		"""by_provider wins over tokens; by_model is a leftover key and is ignored (one limit per provider)."""
		cap = {"tokens": 190000, "by_provider": {"claude": {"tokens": 180000}}}
		self.assertEqual(self.lim({"tokens": 190000})[0], 190000)
		self.assertEqual(self.lim(cap)[0], 180000)
		cap["by_model"] = {"opus": {"tokens": 170000}, "opus-5-5": {"tokens": 160000, "strong_factor": 1.2}}
		self.assertEqual(self.lim(cap), (180000, 1.5))
		self.assertEqual(self.lim(cap, model="claude-sonnet-5-5")[0], 180000)

	def test_small_window(self):
		"""A limit stays HOST_MARGIN below a known window; a by_model entry is ignored."""
		self.assertEqual(self.lim(model=HAIKU)[0], 150000)
		self.assertEqual(self.lim({"by_model": {"haiku": {"tokens": 170000}}}, model=HAIKU)[0], 150000)
		self.assertEqual(self.lim({"tokens": 190000}, model=HAIKU)[0], 200000 - P.HOST_MARGIN)

	def test_bad_values_are_skipped(self):
		"""Text, negative and wrongly typed settings fall back to the next source."""
		for bad in ("many", -5, 0, True, None, [], {}):
			self.assertEqual(self.lim({"tokens": bad})[0], 150000, bad)
		self.assertEqual(self.lim({"by_model": ["x"], "by_provider": "y"}), (150000, 1.5))


class Fx(unittest.TestCase):
	"""A temp project with a copy of the kit, one open task and one agent with a status file."""
	def setUp(self):
		"""Create the project, its state folder and the plugin."""
		self.T = os.path.realpath(tempfile.mkdtemp(prefix="kithandoff-"))
		self.addCleanup(shutil.rmtree, self.T, True)
		self.P = os.path.join(self.T, "proj")
		self.state = os.path.join(self.T, "state")
		os.makedirs(os.path.join(self.P, "docs", "agent-status"))
		os.makedirs(self.state)
		self.kit = os.path.join(self.P, "session-master-kit")
		tkit.copy_kit(self.kit, KIT, skip=(".git", "__pycache__", ".DS_Store", "briefs", "plugins", ".state", "session-master-config.json", "session-master.json", ))
		self.env = dict(os.environ, CLAUDE_PROJECT_DIR=self.P, SESSION_MASTER_PROJECT_DIR=self.P, CLAUDE_MASTER_DIR=self.state, CLAUDE_RAG_DIR=self.state,
		                CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", PYTHONIOENCODING="utf-8",
		                HOME=self.T, USERPROFILE=self.T)
		for k in ("MASTER_NO_PLUGINS", "SESSION_MASTER_DIR", "SESSION_MASTER_PROVIDER", "MASTER_LEDGER_FILE", "MASTER_TASKS_FILE", "MASTER_QUESTIONS_FILE",
		          "MASTER_PROJECT_ONLY", "CONTEXT_CAP_TOKENS", "CONTEXT_CAP_OFF"):
			self.env.pop(k, None)
		with open(os.path.join(self.P, "docs", "hard-rules.md"), "w", encoding="utf-8") as f:
			f.write("# HARD RULES\n1. [for: code] Rule one\n2. Rule two\n")

	def config(self, **conf):
		"""Write the project config."""
		with open(os.path.join(self.kit, "session-master-config.json"), "w", encoding="utf-8") as f:
			json.dump(conf, f)

	def script(self, name, *args, stdin=None, **env):
		"""Run kit script NAME; return (exit code, stdout, stderr)."""
		r = subprocess.run([sys.executable, "-I", os.path.join(self.kit, name), *args], input=stdin, capture_output=True, encoding="utf-8",
		                   cwd=self.P, env=dict(self.env, **env), timeout=450)
		return r.returncode, r.stdout, r.stderr

	def m(self, *args):
		"""Run master.py; return stdout + stderr of a successful call."""
		rc, out, err = self.script("master.py", *args)
		self.assertEqual(rc, 0, out + err)
		return out + err

	def refused(self, *args):
		"""Run master.py; return the output of a call that must fail."""
		rc, out, err = self.script("master.py", *args)
		self.assertNotEqual(rc, 0, out + err)
		self.assertNotIn("Traceback", err)
		return out + err


class Hook(Fx):
	"""context-cap-hook.py with transcripts of a main session and a sub-agent."""
	def transcript(self, ctx, model=OPUS, main=False, name="a1"):
		"""Write a transcript whose last request has CTX tokens; return its path."""
		d = os.path.join(self.T, "tr", "sess" if not main else "")
		path = os.path.join(self.T, "tr", "sess.jsonl") if main else os.path.join(d, "subagents", "agent-%s.jsonl" % name)
		os.makedirs(os.path.dirname(path), exist_ok=True)
		with open(path, "w", encoding="utf-8") as f:
			f.write(json.dumps({"type": "user", "isSidechain": not main}) + "\n")
			f.write(json.dumps({"type": "assistant", "isSidechain": not main, "message": {"model": model, "usage": {
				"input_tokens": 10, "cache_read_input_tokens": ctx - 10, "output_tokens": 5}}}) + "\n")
		return path

	def fire(self, path, **env):
		"""The message the hook adds for transcript PATH ('' = none)."""
		rc, out, err = self.script("context-cap-hook.py", stdin=json.dumps({"session_id": "sess", "transcript_path": path, "hook_event_name": "PostToolUse"}), **env)
		self.assertEqual((rc, err), (0, ""))
		return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out.strip() else ""

	def test_message_names_the_handoff_points(self):
		"""The first message allows finishing and lists all points of the status file; the second one asks to stop."""
		self.assertEqual(self.fire(self.transcript(149000)), "")
		msg = self.fire(self.transcript(155000))
		for part in ("CONTEXT CAP:", "155k", "cap 150k", "under about 30k tokens", "do not hand over", "`STATUS: DONE`", "Done (", "Changed files", "Decisions taken",
		             "Read first (file:lines", "Open steps", "Next command", "Running processes", "`STATUS: HANDOFF`"):
			self.assertIn(part, msg)
		self.assertNotIn("STOP NOW", msg)
		self.assertEqual(self.fire(self.transcript(170000)), "")	# once per level
		strong = self.fire(self.transcript(230000))
		self.assertIn("STOP NOW", strong)
		self.assertIn("`STATUS: HANDOFF`", strong)
		self.assertNotIn("under about 30k", strong)
		self.assertEqual(self.fire(self.transcript(400000)), "")
		self.assertIn("CONTEXT CAP:", self.fire(self.transcript(155000, name="a2")))	# another agent gets its own message

	def test_never_the_main_session(self):
		"""A main-session transcript far above the limit: no message."""
		self.assertEqual(self.fire(self.transcript(900000, main=True)), "")

	def test_limit_of_the_model(self):
		"""One limit per provider for every model of the transcript; by_model is ignored; CONTEXT_CAP_TOKENS wins, a bad value is ignored."""
		self.config(context_cap={"by_model": {"haiku": {"tokens": 100000}}})
		self.assertEqual(self.fire(self.transcript(120000, HAIKU)), "")
		self.config(context_cap={"by_provider": {"claude": {"tokens": 100000}}})
		self.assertIn("cap 100k", self.fire(self.transcript(120000, HAIKU)))
		self.assertIn("cap 100k", self.fire(self.transcript(120000, OPUS, name="a4")))
		self.assertIn("cap 100k", self.fire(self.transcript(120000, OPUS, name="a5"), CONTEXT_CAP_TOKENS="many"))
		self.assertIn("cap 50k", self.fire(self.transcript(60000, OPUS, name="a3"), CONTEXT_CAP_TOKENS="50000"))

	def test_switched_off(self):
		"""`context_cap: false`, `context_cap_hook: off` and CONTEXT_CAP_OFF=1 silence the hook."""
		path = self.transcript(500000)
		for conf in ({"context_cap": False}, {"context_cap_hook": "off"}):
			self.config(**conf)
			self.assertEqual(self.fire(path), "", conf)
		self.config()
		self.assertEqual(self.fire(path, CONTEXT_CAP_OFF="1"), "")
		self.assertIn("STOP NOW", self.fire(path))

	def test_check_without_counts(self):
		"""--check on a transcript without token counts says so and does not guess."""
		path = os.path.join(self.T, "agent-x.jsonl")
		with open(path, "w", encoding="utf-8") as f:
			f.write(json.dumps({"type": "user", "isSidechain": True}) + "\n")
		rc, out, _err = self.script("context-cap-hook.py", "--check", path)
		self.assertEqual(rc, 1)
		self.assertIn("not available", out)


class Registry(Fx):
	"""The HANDOFF state in the registry, agent-done, proc-wait and brief --continue."""
	def setUp(self):
		"""A task, the agent's brief, its work folder, its copy folder and its registration."""
		Fx.setUp(self)
		self.config(tooling={"agent_cache_dir": os.path.join(self.T, "agents")})
		self.m("claim", "boss")
		out = self.m("t-add", "--title", "Job", "Do the job")
		self.assertIn("T1", out)
		self.m("brief", JOB, "--task", "1", "--kind", "code", "--model", "mid")
		self.status = os.path.join(self.P, "docs", "agent-status", JOB + ".md")

	def entry(self):
		"""The registry entry of the job."""
		with open(os.path.join(self.state, "procs.json"), encoding="utf-8") as f:
			found = [e for e in json.load(f) if e.get("agent") == JOB]
		self.assertEqual(len(found), 1, found)
		return found[0]

	def end(self, last, text="# job\n- step one done\n"):
		"""Write the status file with LAST as its last line."""
		with open(self.status, "w", encoding="utf-8") as f:
			f.write(text + last + "\n")

	def task_open(self):
		"""True while T1 is open in the tasks view."""
		return "- Status: open" in self.m("t-show", "1") or "open" in self.m("t-show", "1").lower().split("status", 1)[1][:40]

	def test_state_and_hint(self):
		"""procs, status-all and proc-wait show HANDOFF with the next command; DONE, FAILED and a later line are no handoff."""
		self.assertIn("REGISTERED", self.m("procs"))
		self.end("STATUS: HANDOFF")
		for cmd in (("procs",), ("status-all",)):
			out = self.m(*cmd)
			self.assertIn("HANDOFF", out, cmd)
			self.assertIn("brief %s --continue" % JOB, out, cmd)
		self.assertNotIn("final", self.entry())
		self.assertIn("AGENT %s HANDOFF" % JOB, self.m("proc-wait"))
		self.assertIn("nothing to watch", self.m("proc-wait"))	# announced once
		self.assertNotIn("final", self.entry())
		self.end("STATUS: DONE")
		self.assertNotIn("--continue", self.m("procs"))

	def test_agent_done_keeps_the_job(self):
		"""agent-done of a handoff records the tokens; task, work folder and registry entry stay; the successor's tokens count too."""
		work = self.entry().get("work_dir")
		self.assertTrue(os.path.isdir(work), work)
		with open(os.path.join(work, "keep.txt"), "w") as f:
			f.write("x")
		self.end("STATUS: HANDOFF")
		out = self.m("agent-done", JOB, "--tokens", "210000")
		self.assertIn("handed off", out)
		self.assertTrue(os.path.isfile(os.path.join(work, "keep.txt")))
		self.assertFalse(self.entry().get("done") or self.entry().get("archived"))
		self.assertTrue(self.task_open())
		self.m("brief", JOB, "--continue")
		self.assertTrue(os.path.isfile(os.path.join(work, "keep.txt")))
		self.end("STATUS: DONE", "Hard rules read: docs/hard-rules.md\n")
		self.m("agent-done", JOB, "--tokens", "90000")
		rows = lf.facts(os.path.join(self.P, "docs", "ledger.jsonl"))
		self.assertEqual(sum(r.get("tokens") or 0 for r in rows if isinstance(r.get("tokens"), int)), 300000, rows)

	def successor_closes(self, job, *extra, note=None):
		"""Register JOB after a handoff; agent-done, status-all and procs ask for no successor."""
		self.end("STATUS: HANDOFF")
		self.assertRegex(self.m("status-all"), r"(?m)^%s HANDOFF" % JOB)
		self.m("brief", job, "--task", "1", "--kind", "code", "--model", "mid", *extra)
		with open(os.path.join(self.state, "procs.json"), encoding="utf-8") as f:
			name = json.load(f)[-1]["agent"]
		out = self.m("agent-done", JOB, "--tokens", "1000", *(("--note", note % name) if note else ()))
		self.assertIn("continued by " + name, out)
		self.assertNotIn("start its successor", out)
		listed = self.m("status-all")
		self.assertNotRegex(listed, r"(?m)^%s HANDOFF" % JOB)
		self.assertNotIn("brief %s --continue" % JOB, listed + self.m("procs"))

	def test_successor_by_name(self):
		"""The job name plus a number."""
		self.successor_closes("t1-job2")

	def test_what_does_not_continue_a_handoff(self):
		"""A successor by name that was cancelled or failed, also when archived, and a job that ran beside this one."""
		self.successor_closes("t1-job2")
		procs = os.path.join(self.state, "procs.json")
		with open(procs, encoding="utf-8") as f:
			before = json.load(f)
		self.assertEqual(before[-1]["agent"][:7], "t1-job2")
		own = os.path.join(self.P, before[-1]["status"])
		late = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() + 3600))
		for name, last, fields, ended, goes_on in (("lives", "- step", {}, None, True), ("cancelled", "STATUS: CANCELLED", {}, None, False),
		                                    ("failed, archived", "STATUS: FAILED no", {"archived": True}, None, False),
		                                    ("done, archived", "STATUS: DONE", {"archived": True}, None, True), ("beside it", "- step", {}, late, False)):
			with self.subTest(name):
				rows = [dict(e, **(fields if e is before[-1] else {"worker_exit": ended} if ended else {})) for e in before]
				with open(procs, "w", encoding="utf-8") as f:
					json.dump(rows, f)
				with open(own, "w", encoding="utf-8") as f:
					f.write("# job\n" + last + "\n")
				self.assertEqual("brief %s --continue" % JOB in self.m("status-all"), not goes_on, name)

	def test_successor_by_continues(self):
		"""Another name, briefed with --continues."""
		self.successor_closes("other-job", "--continues", JOB)

	def test_successor_by_note(self):
		"""Another name, told by the closing note."""
		self.successor_closes("noted-job", note="continued by %s")

	def test_continue_brief(self):
		"""The successor's brief: same job, status file, work folder, tasks, model and kinds; the state is RUNNING again."""
		before = self.entry()
		self.end("STATUS: HANDOFF")
		self.m("brief", JOB, "--continue")
		briefs = [os.path.join(r, n) for r, _d, names in os.walk(self.P) for n in names if n.startswith(JOB + "-continue")]
		self.assertEqual(len(briefs), 1, briefs)
		with open(briefs[0], encoding="utf-8") as f:
			text = f.read()
		for part in (JOB, "docs/agent-status/%s.md" % JOB, "T1", "rules --kind code", "STATUS: HANDOFF", before["work_dir"], "MODEL:",
		             "Read first ONLY", "Next command", "never earlier"):
			self.assertIn(part, text)
		self.assertNotRegex(text, r"\{[a-z_]+\}")
		self.assertLess(len(text), 5000)
		after = self.entry()
		self.assertEqual((after["tasks"], after["status"], after["work_dir"]), (before["tasks"], before["status"], before["work_dir"]))
		self.assertIn("REGISTERED", self.m("procs"))
		with open(self.status, encoding="utf-8") as f:
			status = f.read()
		self.assertIn("step one done", status)
		self.assertIn("STATUS: HANDOFF\n", status)
		self.assertIn("successor briefed", status.splitlines()[-1])
		self.assertIn("still RUNNING", self.refused("brief", JOB, "--continue"))	# a second one only after the next handoff
		with open(self.status, "a", encoding="utf-8") as f:
			f.write("STATUS: HANDOFF\n")
		self.assertIn("-continue-2", self.m("brief", JOB, "--continue"))

	def test_brief_beside_the_scripts(self):
		"""The original brief is also found with the scripts of the job: tools/jobs/<job>, and tools/<job> of earlier versions."""
		brief, procs = Path(self.entry()["brief_path"]), Path(self.state, "procs.json")
		text = brief.read_text(encoding="utf-8")
		brief.unlink()
		for folder, successor in (("tools/", "-continue.md"), ("tools/jobs/", "-continue-2.md")):
			place = Path(self.P, folder, JOB, "brief.md")
			place.parent.mkdir(parents=True)
			place.write_text(text, encoding="utf-8")
			procs.write_text(json.dumps([dict(e, brief_path=None) for e in json.loads(procs.read_text(encoding="utf-8"))]), encoding="utf-8")
			self.end("STATUS: HANDOFF")
			self.m("brief", JOB, "--continue")
			self.assertIn(folder + JOB + "/brief.md", brief.with_name(JOB + successor).read_text(encoding="utf-8"))

	def test_scripts_of_a_job(self):
		"""The facts of a job's brief and its newest files are read in tools/jobs/<job>, and in tools/<job> of earlier versions."""
		code = ("import json, sys; sys.path.insert(0, sys.argv[1]); import master as m; job = sys.argv[2]; "
		        "print(json.dumps([m._submod('agent_metadata').Sources([])._notes(job, {}), [p for _, p in m.recent_files({'agent': job})]]))")
		for folder, model in (("tools", "old-1"), ("tools/jobs", "new-1")):
			place = Path(self.P, folder, "t9-other")
			place.mkdir(parents=True)
			(place / "brief.md").write_text("MODEL: %s\n" % model, encoding="utf-8")
			r = subprocess.run([sys.executable, "-c", code, self.kit, "t9-other"], capture_output=True, encoding="utf-8", cwd=self.P, env=self.env, timeout=450)
			self.assertEqual(r.returncode, 0, r.stderr)
			fields, files = json.loads(r.stdout)
			self.assertEqual((fields.get("model"), files), (model, [folder + "/t9-other/brief.md"]))

	def test_old_agent_id_is_dropped(self):
		"""The successor's entry does not carry the id of the stopped agent."""
		path = os.path.join(self.state, "procs.json")
		with open(path, encoding="utf-8") as f:
			rows = json.load(f)
		for e in rows:
			if e.get("agent") == JOB:
				e["agent_id"] = "abc123"
		with open(path, "w", encoding="utf-8") as f:
			json.dump(rows, f)
		self.end("STATUS: HANDOFF")
		self.m("brief", JOB, "--continue")
		self.assertNotEqual(self.entry().get("agent_id"), "abc123")

	def test_refusals_and_other_ends(self):
		"""Running, finished and unknown jobs are refused; FAILED may be continued; --no-register and --write change nothing else."""
		self.end("working")
		self.assertIn("still RUNNING", self.refused("brief", JOB, "--continue"))
		self.end("STATUS: DONE")
		self.assertIn("--continues", self.refused("brief", JOB, "--continue"))
		self.assertIn("no status file", self.refused("brief", "t9-nothing-20261215", "--continue"))
		self.end("STATUS: FAILED out of disk")
		self.refused("brief", JOB, "--continue", "--board", "x")
		with open(self.status, "rb") as f:
			before = f.read()
		target = os.path.join(self.T, "next.md")
		self.m("brief", JOB, "--continue", "--no-register", "--write", target)
		with open(self.status, "rb") as f:
			self.assertEqual(f.read(), before)
		with open(target, encoding="utf-8") as f:
			self.assertIn("out of disk", f.read())
		self.assertIn("not overwritten", self.refused("brief", JOB, "--continue", "--write", target))

	def test_not_a_close_candidate(self):
		"""close-status does not offer the status file of a handed-off agent."""
		self.end("STATUS: HANDOFF")
		old = os.path.getmtime(self.status) - 30 * 86400
		os.utime(self.status, (old, old))
		rc, out, err = self.script("master.py", "close-status")
		self.assertNotIn("Traceback", err)
		self.assertNotIn(JOB, out)


class Loop(Fx):
	"""The task-loop plugin with a handed-off agent."""
	def setUp(self):
		"""Load the plugin from a kit copy and write one handed-off agent."""
		Fx.setUp(self)
		os.makedirs(os.path.join(self.kit, "plugins"))
		shutil.copy(os.path.join(ROOT, "examples", "plugins", "task_progress.py"), os.path.join(self.kit, "plugins"))
		self.tp = load("handoff_task_progress", os.path.join(self.kit, "plugins", "task_progress.py"))
		self.agent = {"kind": "agent", "agent": JOB, "tasks": [5], "status": "docs/agent-status/%s.md" % JOB, "added": "2026-12-15 10:00:00"}
		self.titles = {5: {"title": "Job", "open": True, "status": "open"}}
		self.write("STATUS: HANDOFF")

	def write(self, last):
		"""Write the status file with LAST as its last line."""
		with open(os.path.join(self.P, "docs", "agent-status", JOB + ".md"), "w", encoding="utf-8") as f:
			f.write("# job\n%s\n" % last)

	def test_line_for_the_master(self):
		"""One line asks for the successor while the task is open; none after the successor's line, the end of the task or an archive."""
		(line,) = self.tp._handoff_lines([self.agent], self.titles, self.P)
		self.assertIn("brief %s --continue" % JOB, line)
		self.assertIn("T5 open", line)
		self.assertFalse(self.tp._agent_running(self.agent, self.P))
		self.assertEqual(self.tp._handoff_lines([self.agent], {5: {"open": False}}, self.P), [])
		self.assertEqual(self.tp._handoff_lines([dict(self.agent, archived=True)], self.titles, self.P), [])
		self.write("STATUS: HANDOFF\n- 2026-12-15 12:00 successor briefed: x")
		self.assertEqual(self.tp._handoff_lines([self.agent], self.titles, self.P), [])
		self.assertFalse(self.tp._agent_running(self.agent, self.P))

	def test_not_finished(self):
		"""The task gets no "all agents done" line; with STATUS: DONE it does."""
		self.assertEqual(self.tp._agents_done_tasks(self.titles, [], [self.agent], self.P), [])
		self.write("STATUS: DONE")
		self.assertEqual(self.tp._agents_done_tasks(self.titles, [], [self.agent], self.P), [5])

	def test_owner_stays(self):
		"""reconcile_owners leaves the task in_progress for a handoff and sets it in review after DONE."""
		procs = os.path.join(self.T, "procs.json")
		with open(procs, "w", encoding="utf-8") as f:
			json.dump([dict(self.agent, run_id="run")], f)
		book = lf.Progress(self, self.T, self.tp, (5,))
		book.update(5, state="in_progress", actor=JOB, origin="agent", owner_run="run", now=1000)
		self.assertEqual(self.tp.reconcile_owners(procs, self.P, now=2000), [])
		self.write("STATUS: DONE")
		self.assertEqual(self.tp.reconcile_owners(procs, self.P, now=2000), [5])


if __name__ == "__main__":
	unittest.main()
