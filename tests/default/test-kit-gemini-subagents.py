#!/usr/bin/env python3
"""Antigravity sub-agents: they are agents for the guards, the reminders and the registry, and their transcripts are read as agy writes them."""
import io
import json
import os
from pathlib import Path
import sys
import time
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "session-master-kit"))

tkit.load("master")	# makes the package smk importable
import providers  # noqa: E402

G = providers.get_provider("gemini")
ROOT_ID, CHILD = "aaaaaaaa-1111-2222-3333-444444444444", "bbbbbbbb-1111-2222-3333-444444444444"
NOW = 1800000000


def payload(project, cid=CHILD, root=ROOT_ID, event="PreInvocation", tool=None, args=None, **extra):
	"""An agy 1.6.4 hook payload, shortened; ROOT None = an older agy."""
	data = dict(conversationId=cid, workspacePaths=[project], cwd=project, hookEventName=event,
	            modelName="gemini-helium-low", **extra)
	if root:
		data["rootConversationId"] = root
	if tool:
		data["toolCall"] = dict(id="call_1", name=tool, args=args or {})
	return data


def launch_result(project, cid=CHILD):
	"""The result text of invoke_subagent as agy words it."""
	body = dict(conversationId=cid, logAbsoluteUri="file:///x/transcript.jsonl", workspaceUris=[Path(project).as_uri()])
	return "Created the following subagent:\n%s\nThe subagent will send you a message when it has completed its task." % json.dumps(body, indent=2)


class Fixture(unittest.TestCase):
	"""A disposable project with one unread inbox post."""

	def setUp(self):
		"""Point every kit variable into the fixture."""
		self.p = tkit.temp_project("gem-sub-")
		self.project = os.path.realpath(self.p.proj)
		self.kit = tkit.copy_kit(os.path.join(self.project, "session-master-kit"))
		os.makedirs(self.p.state, exist_ok=True)
		with open(os.path.join(self.p.state, "master-inbox.jsonl"), "w", encoding="utf-8") as f:
			f.write(json.dumps({"from": "dashboard", "text": "hello"}) + "\n")
		self.p.env.update(SESSION_MASTER_DIR=self.p.state, SESSION_MASTER_PROJECT_DIR=self.project,
		                  SESSION_MASTER_NO_TASK_LOOP="1")

	def hook(self, script, args, data, **env):
		"""Run one hook on DATA; its standard output."""
		rc, out, err = self.p.run(os.path.join(self.kit, script), *args, stdin=json.dumps(data), env=dict(self.p.env, **env))
		self.assertEqual(rc, 0, err)
		self.err = err
		return out


class Identity(Fixture):
	"""Fault 1: who is an agent."""

	def agent_of(self, data):
		"""The sub-agent id the hooks see."""
		return providers.hook_agent_id(providers.normalize_hook_payload(data)[1])

	def test_id(self):
		"""Only a conversation below another root is a sub-agent; an older payload stays the session."""
		self.assertEqual(self.agent_of(payload(self.project)), CHILD)
		self.assertEqual(self.agent_of(payload(self.project, cid=ROOT_ID)), "")
		self.assertEqual(self.agent_of(payload(self.project, root=None)), "")

	def test_guard(self):
		"""A sub-agent may not end programs by name or write the handover; the root conversation and an older payload may."""
		cases = [("run_command", {"CommandLine": "pkill -f python"}),
		         ("write_file", {"Path": os.path.join(self.project, "docs", "handover.md"), "Content": "x"})]
		for tool, args in cases:
			def verdict(**who):
				out = self.hook("master.py", ["hook"], payload(self.project, event="PreToolUse", tool=tool, args=args, **who))
				return json.loads(out)["decision"]
			self.assertEqual(verdict(), "deny", tool)
			self.assertEqual(verdict(cid=ROOT_ID), "allow", tool)
			self.assertEqual(verdict(root=None), "allow", tool)


class Inbox(Fixture):
	"""Faults 1 and 8: MASTER INBOX is for the master only."""

	def seen(self, data, **env):
		"""True when the context hook shows the inbox."""
		return "MASTER INBOX" in self.hook("main-context-hook.py", [], data, **env)

	def test_antigravity(self):
		"""Root and older payloads see it, a sub-agent and a launched agent do not."""
		self.assertFalse(self.seen(payload(self.project)))
		self.assertFalse(self.seen(payload(self.project, cid="cccccccc-1", root="cccccccc-1"), SMK_AGENT_JOB="job1"))
		self.assertTrue(self.seen(payload(self.project, cid=ROOT_ID)))
		self.assertTrue(self.seen(payload(self.project, cid="dddddddd-1", root=None)))

	def test_claude_and_codex(self):
		"""The session sees it as before; the process of a started agent does not."""
		for n, host in enumerate(({}, {"turn_id": "turn-1", "model": "gpt-6-luna"})):
			data = dict(host, cwd=self.project, hook_event_name="UserPromptSubmit", prompt="go")
			self.assertFalse(self.seen(dict(data, session_id="agent-%d" % n), SMK_AGENT_JOB="job1"))
			self.assertTrue(self.seen(dict(data, session_id="session-%d" % n)))


	def test_session_of_the_lock(self):
		"""The session the lock names sees the inbox, also when it inherited SMK_AGENT_JOB from an agent's shell."""
		with open(os.path.join(self.p.state, "master.json"), "w", encoding="utf-8") as f:
			json.dump({"name": "m", "session_id": "master-sid"}, f)
		data = dict(cwd=self.project, hook_event_name="UserPromptSubmit", prompt="go", session_id="master-sid")
		self.assertTrue(self.seen(data, SMK_AGENT_JOB="job1"))
		self.assertFalse(self.seen(dict(data, session_id="other-sid"), SMK_AGENT_JOB="job1"))
		with open(os.path.join(self.p.state, "master.json"), "w", encoding="utf-8") as f:
			json.dump({"name": "m"}, f)	# a lock that names no session
		self.assertFalse(self.seen(dict(data, session_id="third-sid"), SMK_AGENT_JOB="job1"))

	def lock(self, **who):
		"""Write a master lock that names the session by WHO."""
		with open(os.path.join(self.p.state, "master.json"), "w", encoding="utf-8") as f:
			json.dump(dict(name="m", **who), f)

	def test_lock_with_thread_id(self):
		"""A lock that names its session by thread id only counts as naming it."""
		self.lock(thread_id="master-thread")
		data = dict(cwd=self.project, hook_event_name="UserPromptSubmit", prompt="go", session_id="master-thread")
		self.assertTrue(self.seen(data, SMK_AGENT_JOB="job1"))

	def test_agent_without_session_id(self):
		"""An agent process whose payload has no session id gets no inbox, and the rest of the hook still runs."""
		index = os.path.join(self.project, ".smk", "db", "docs.sqlite")
		os.makedirs(os.path.dirname(index), exist_ok=True)
		open(index, "wb").close()
		data = dict(cwd=self.project, hook_event_name="UserPromptSubmit", prompt="go")
		out = self.hook("main-context-hook.py", [], data, SMK_AGENT_JOB="job1")
		self.assertIn("SHARED SQLITE RAG", out, self.err)
		self.assertNotIn("MASTER INBOX", out)

	def test_search_notice(self):
		"""The search index notice shown to a sub-agent does not use up the session's own."""
		index = os.path.join(self.project, ".smk", "db", "docs.sqlite")
		os.makedirs(os.path.dirname(index), exist_ok=True)
		open(index, "wb").close()
		data = dict(cwd=self.project, hook_event_name="UserPromptSubmit", prompt="go", session_id="s1")
		for who in ({"agent_id": "a1"}, {}):
			self.assertIn("SHARED SQLITE RAG", self.hook("main-context-hook.py", [], dict(data, **who)), who)


class Ends(Fixture):
	"""The end of a turn and the start of a session belong to the master, not to a sub-agent."""

	def stop(self, text, **who):
		"""Run the Stop hook on a transcript whose last answer is TEXT."""
		log = os.path.join(self.project, "tr.jsonl")
		with open(log, "w", encoding="utf-8") as f:
			f.write(json.dumps({"type": "PLANNER_RESPONSE", "content": text}) + "\n")
		data = payload(self.project, event="Stop", transcriptPath=log, continuationActive=False, **who)
		return self.hook("master.py", ["stop-hook"], data)

	def start(self, **who):
		"""Run the SessionStart hook of a session that starts up."""
		return self.hook("master.py", ["session-hook"], payload(self.project, event="SessionStart", source="startup", **who))

	def test_continued_stop(self):
		"""A sub-agent's stop after a blocked stop gets nothing, also with unread posts for the master."""
		chain = os.path.join(self.p.state, "stop-chain.json")
		before = json.dumps({"lines": ["MASTER-LINE"], "ts": 1})
		with open(chain, "w", encoding="utf-8") as f:
			f.write(before)
		data = payload(self.project, event="Stop", continuationActive=True)
		self.assertEqual(self.hook("master.py", ["stop-hook"], data).strip(), "{}")
		with open(chain, encoding="utf-8") as f:
			self.assertEqual(f.read(), before)

	def test_start_keeps_the_master_state(self):
		"""A sub-agent's start neither forgets a delivered notice nor finishes an inbox archive; the root's start does both."""
		notices = os.path.join(self.p.state, "tier-notices.json")
		pending = os.path.join(self.p.state, "master-inbox.jsonl.pending")
		for cid, kept in ((CHILD, True), (ROOT_ID, False)):
			with open(notices, "w", encoding="utf-8") as f:
				json.dump({cid: {"ts": time.time()}}, f)
			if kept:
				with open(pending, "w", encoding="utf-8") as f:
					f.write("{}")	# an unfinished archive: whoever tries to finish it fails
			elif os.path.exists(pending):
				os.remove(pending)
			self.start(cid=cid)
			with open(notices, encoding="utf-8") as f:
				self.assertEqual(cid in json.load(f), kept, cid)
			self.assertEqual(os.path.exists(pending), kept)

	def test_start_optimisation_line(self):
		"""The line of the opt-in system optimisations is for the session, not for a sub-agent."""
		items = ["cache-tag", "time-machine", "no-index", "fast-copies", "disk", "sweep"]
		with open(os.path.join(self.kit, "session-master.json"), "w", encoding="utf-8") as f:
			json.dump({"system_optimisations": {"enabled": True, "disabled": items, "disk_warn_pct": 0, "disk_warn_gb": 0}}, f)
		with open(os.path.join(self.p.state, "system-optimisations.json"), "w", encoding="utf-8") as f:
			json.dump({"pending": ["PENDING-LINE"]}, f)
		self.assertNotIn("PENDING-LINE", self.start())
		self.assertIn("PENDING-LINE", self.start(cid=ROOT_ID))

	def test_stop_question(self):
		"""Only the root and an older payload are told to ask through the dashboard."""
		question = "Should I delete the folder now?"
		self.assertEqual(self.stop(question).strip(), "{}")
		self.assertIn("q-add", self.stop(question, cid=ROOT_ID))
		self.assertIn("q-add", self.stop(question, root=None))

	def test_stop_chain(self):
		"""A sub-agent's stop leaves the master's stop chain as it is."""
		chain = os.path.join(self.p.state, "stop-chain.json")
		before = json.dumps({"lines": ["MASTER-LINE"], "ts": 1})
		with open(chain, "w", encoding="utf-8") as f:
			f.write(before)
		self.stop("done")
		with open(chain, encoding="utf-8") as f:
			self.assertEqual(f.read(), before)

	def test_session_start(self):
		"""A sub-agent gets no handovers."""
		other = os.path.join(os.path.realpath(self.p.tmp), "other")
		for folder, word in ((self.project, "HOMEHANDOVER"), (other, "OTHERHANDOVER")):
			os.makedirs(os.path.join(folder, "docs"), exist_ok=True)
			with open(os.path.join(folder, "docs", "handover.md"), "w", encoding="utf-8") as f:
				f.write(word + " next steps\n")
		with open(os.path.join(self.kit, "session-master.json"), "w", encoding="utf-8") as f:
			json.dump({"projects": {"other": {"folder": other}}}, f)
		out = self.hook("master.py", ["session-hook"], payload(self.project, event="SessionStart"))
		self.assertNotIn("HANDOVER", out.upper())
		out = self.hook("master.py", ["session-hook"], payload(self.project, cid=ROOT_ID, event="SessionStart"))
		self.assertIn("HANDOVER", out.upper())


class Reminders(unittest.TestCase):
	"""The reply reminders and the watchdog lines of the master stay away from a sub-agent."""

	def test_master_lines(self):
		"""The process of a sub-agent is the master's: only the payload tells them apart."""
		from smk.agents import overview
		from smk.hooks import common
		from smk.pluginhost import loader
		from smk.session import master_lock
		ledger = common._submod("ledger")
		for root, expected in ((None, True), (ROOT_ID, False)):
			data = providers.normalize_hook_payload(payload("/nowhere", root=root))[1]
			out = io.StringIO()
			with patch.object(master_lock, "read_lock", return_value={"name": "m"}), patch.object(master_lock, "master_blocks", return_value=None), \
			     patch.object(ledger, "pending_questions", return_value=["REPLY-LINE"]), patch.object(loader, "loaded_plugins", return_value=[]), \
			     patch.object(overview, "watchdog_lines", return_value=["WATCHDOG-LINE"]), patch.object(common, "changed_lines", lambda d, lines: lines), \
			     redirect_stdout(out):
				common._context_hook("prompt", "PreInvocation", "", data, protocol="antigravity")
			self.assertEqual("REPLY-LINE" in out.getvalue(), expected, out.getvalue())
			self.assertEqual("WATCHDOG-LINE" in out.getvalue(), expected, out.getvalue())


class Registration(Fixture):
	"""Fault 3: the launched sub-agent gets its id and model."""

	def test_agent_hook(self):
		"""The real launch payload of agy 1.6.4; the check before the call gets no model."""
		args = dict(Model="flash_lite", Role="Agent One", TypeName="self",
		            Prompt="Write docs/agent-status/job-one.md. STOP AFTER: reply DONE.")
		data = payload(self.project, cid=ROOT_ID, event="PostToolUse", tool="invoke_subagent", args=args,
		               result=launch_result(self.project), error="")
		out = self.hook("master.py", ["agent-hook"], data)
		self.assertEqual(out.strip(), "{}", self.err)
		with open(os.path.join(self.p.state, "procs.json"), encoding="utf-8") as f:
			saved = json.load(f)
		row = next(r for r in (saved if isinstance(saved, list) else saved["procs"]) if r.get("agent") == "job-one")
		self.assertEqual((row.get("agent_id"), row.get("brief_model")), (CHILD, "flash_lite"))
		before = providers.normalize_hook_payload(payload(self.project, event="PreToolUse", tool="invoke_subagent", args=args))[1]
		self.assertNotIn("model", before["tool_input"])

	def test_other_results(self):
		"""A result that is no launch of one sub-agent gives no id and does not fail."""
		for result in (None, "[1]", "refused", launch_result(self.project, cid="../../x")):
			data = payload(self.project, cid=ROOT_ID, event="PostToolUse", tool="invoke_subagent", args={}, result=result)
			self.assertNotIn("tool_response", providers.normalize_hook_payload(data)[1], result)


class Transcripts(Fixture):
	"""Faults 2 and 4: transcripts as agy 1.6.4 writes them (no cwd, arguments as JSON text)."""

	def setUp(self):
		"""A brain folder of its own."""
		super().setUp()
		self.brain = Path(self.p.tmp) / "brain"
		env = patch.dict(os.environ, ANTIGRAVITY_BRAIN_DIR=str(self.brain))
		env.start()
		self.addCleanup(env.stop)

	def log(self, cid, *rows):
		"""Write the transcript of CID with activity at NOW."""
		path = self.brain / cid / ".system_generated" / "logs" / "transcript.jsonl"
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_text("".join(json.dumps(dict(r, step_index=str(i))) + "\n" for i, r in enumerate(rows)), encoding="utf-8")
		os.utime(path, (NOW, NOW))
		return str(path)

	def request(self, tools, tokens=100, **extra):
		"""One model response."""
		return dict(type="PLANNER_RESPONSE", created_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW)),
		            input_tokens=str(tokens), cache_read_tokens="0", tool_calls=tools, **extra)

	def result(self, project):
		"""The transcript row of a launch result."""
		return dict(type="GENERIC", content="Created At: 2026-12-24T21:03:54Z\nCompleted At: 2026-12-24T21:03:54Z\n" + launch_result(project))

	def test_native_list(self):
		"""Id, role, model and state; a launch into another folder is not listed."""
		call = dict(name="invoke_subagent", args=dict(Role=json.dumps("Agent One"), Prompt=json.dumps("private")))
		self.log(CHILD, self.request([dict(name="run_command", args={})], model="gemini-3.5-flash-lite"))
		self.log(ROOT_ID, self.request([call]), self.result(self.project))
		self.assertEqual(G.native_agent_jobs(self.project, NOW), [dict(provider="gemini", agent_id=CHILD, parent=ROOT_ID, state="RUNNING",
		                                                               description="Agent One", model="gemini-3.5-flash-lite")])
		self.log(ROOT_ID, self.request([call]), self.result(self.project + "2"))
		self.assertEqual(G.native_agent_jobs(self.project, NOW), [])

	def test_compactions(self):
		"""Each CHECKPOINT row is one compaction, with the sizes of the requests around it."""
		check = dict(type="CHECKPOINT", created_at="2026-12-10T23:05:41Z", input_tokens="3175", cache_read_tokens="510521")
		path = self.log(ROOT_ID, self.request([], 510710), check, self.request([], 21783))
		for given in (path, None):
			self.assertEqual(G.compaction_summary(self.project, ROOT_ID, given),
			                 (1, dict(timestamp="2026-12-10T23:05:41Z", pre_tokens=510710, post_tokens=21783)))
		self.assertIsNone(G.compaction_transcript((self.project,), ROOT_ID))
		self.log(ROOT_ID, dict(type="USER_INPUT", content="in %s" % self.project), self.request([], 510710), check)
		providers._flush_project_mention_cache()
		self.assertEqual(G.compaction_transcript((self.project,), ROOT_ID), path)
		self.log(CHILD, self.request([]))
		self.assertEqual(G.compaction_summary(self.project, CHILD), (0, None))
		self.assertIsNone(G.compaction_summary(self.project, "eeeeeeee-0"))


	def launch(self, role):
		"""One launch call, its role as JSON text."""
		return dict(name="invoke_subagent", args=dict(Role=json.dumps(role), Prompt=json.dumps("private")))

	def test_two_launches(self):
		"""Each child keeps its own role and the model of its last request; long roles are cut to one line."""
		other = "cccccccc-1111-2222-3333-444444444444"
		self.log(CHILD, self.request([], model="old-model"), self.request([], model="new-model"))
		self.log(other, self.request([]))
		self.log(ROOT_ID, self.request([self.launch("one\n  two " + "x" * 200), self.launch("Second")]),
		         self.result(self.project), dict(type="GENERIC", content=launch_result(self.project, cid=other)))
		rows = {r["agent_id"]: r for r in G.native_agent_jobs(self.project, NOW)}
		self.assertEqual(rows[CHILD]["description"], ("one two " + "x" * 200)[:120])
		self.assertEqual(rows[CHILD]["model"], "new-model")
		self.assertEqual(rows[other]["description"], "Second")

	def test_folder_with_space(self):
		"""The project of a launch is percent-encoded."""
		project = self.project + " two"
		self.log(CHILD, self.request([]))
		self.log(ROOT_ID, self.request([self.launch("a")]), self.result(project))
		self.assertEqual([r["agent_id"] for r in G.native_agent_jobs(project, NOW)], [CHILD])

	def checkpoint(self, stamp="2026-12-10T23:05:41Z"):
		"""One compaction row."""
		return dict(type="CHECKPOINT", created_at=stamp)

	def test_sizes_after(self):
		"""The first request after a compaction gives its size, also to two compactions in a row."""
		path = self.log(ROOT_ID, self.request([], 500), self.checkpoint(), self.checkpoint("2026-12-10T23:06:41Z"),
		                self.request([], 100), self.request([], 200))
		self.assertEqual([(e["pre_tokens"], e["post_tokens"]) for e in G.compaction_events(self.project, ROOT_ID, path)],
		                 [(500, 100), (500, 100)])

	def test_self_compaction(self):
		"""A compaction the session asked for is marked."""
		path = self.log(ROOT_ID, self.request([], 500), self.checkpoint(), self.request([], 100))
		asked = os.path.join(self.p.tmp, "compactions.jsonl")
		start = providers._iso_to_epoch("2026-12-10T23:05:41Z")
		with open(asked, "w", encoding="utf-8") as f:
			f.write(json.dumps(dict(event="self", provider="gemini", session_id=ROOT_ID, ts=start)) + "\n")
		self.assertEqual([e.get("kind") for e in G.compaction_events(self.project, ROOT_ID, path, log_path=asked)], ["self"])

	def test_session_id_is_a_name(self):
		"""A session id with path parts reads nothing."""
		for folder in (self.brain.parent, self.brain.parent / "x"):
			log = folder / ".system_generated" / "logs" / "transcript.jsonl"
			log.parent.mkdir(parents=True, exist_ok=True)
			log.write_text("", encoding="utf-8")
		self.brain.mkdir(exist_ok=True)
		for sid in ("..", "../x"):
			self.assertIsNone(G._agy_transcript(sid), sid)


class Texts(Fixture):
	"""Faults 5, 6 and 7."""

	def test_stop_entry(self):
		"""The Antigravity template asks at the end of a turn."""
		with open(tkit.kit_path("templates/hooks.antigravity.example.json"), encoding="utf-8") as f:
			stop = json.load(f)["session-master"]["Stop"]
		self.assertTrue(stop[0]["command"].endswith("hook.sh stop-hook"))

	def test_apply_gemini(self):
		"""Inside Antigravity nothing is written, unless a file is named."""
		target = os.path.join(self.project, ".gemini", "settings.json")
		env = dict(self.p.env, ANTIGRAVITY_CONVERSATION_ID=ROOT_ID)
		rc, out, err = self.p.run(os.path.join(self.kit, "master.py"), "context-tune", "--apply-gemini", env=env)
		self.assertEqual(rc, 0, err)
		self.assertIn("Gemini CLI only", out)
		self.assertFalse(os.path.exists(target))
		rc, out, err = self.p.run(os.path.join(self.kit, "master.py"), "context-tune", "--apply-gemini", "--settings", "other.json", env=env)
		self.assertEqual(rc, 0, err)
		self.assertTrue(os.path.exists(os.path.join(self.project, "other.json")), out)
		self.assertIn("Gemini CLI only", G.COMPACT_SETTING)

	def test_claim_without_ps(self):
		"""An unreadable process table is named as the cause; without it the text stays."""
		from smk.session import master_lock, processes
		for unreadable in (True, False):
			with patch.object(processes, "session_pid_and_provider", return_value=(None, None)), \
			     patch.object(processes, "walk_unreadable", return_value=unreadable):
				with self.assertRaises(Exception) as caught:
					master_lock.take_lock("m")
			self.assertEqual("does not permit `ps`" in str(caught.exception), unreadable)

	def test_claim_when_sandbox_refuses_ps_and_kill(self):
		"""Without `ps` only a proven dead process (False) keeps the general text; a refused kill (None) names the sandbox."""
		from smk.session import master_lock, processes
		for alive, named in ((None, True), (True, True), (False, False)):
			with self.subTest(alive=alive), patch.object(processes, "ps", return_value=None), \
			     patch.object(processes.PC, "pid_alive", return_value=alive), patch.object(processes.P, "env_session_pid", return_value=None), \
			     patch.object(processes.time, "sleep"):
				with self.assertRaises(Exception) as caught:
					master_lock.take_lock("m")
				self.assertEqual("does not permit `ps`" in str(caught.exception), named, str(caught.exception))


if __name__ == "__main__":
	unittest.main()
