#!/usr/bin/env python3
"""Self-compaction: provider fields, saved setting (CLI, dashboard), the hint of the master near its limit and the installed Claude mod.
Run: python3 -I tests/default/test-kit-self-compaction.py [KIT_ROOT]"""
import contextlib
import fnmatch
import glob
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402
import dashfix as F  # noqa: E402  (reads the kit root from argv[1])
from dash_request import Client  # noqa: E402
sys.path.pop(0)

sys.argv = sys.argv[:1] + [a for a in sys.argv[1:] if a.startswith("-")]
ROOT = F.SRC
SRC_KIT = os.path.join(ROOT, "session-master-kit")
MOD = ".claude/skills/compact-on-request"
FILES = (".claude-plugin/plugin.json", "hooks/hooks.json", "hooks/register.ts", "tests/register.test.ts", "README.md")
HINT = "Context %dk of %dk: compact at the next clean point: 1) move everything worth keeping that stands only in this conversation (orders and decisions of the user, facts, commands, lessons) into the docs, one place per fact; 2) rewrite the handover; 3) then end the answer with [[compact now]]"


def text(*parts):
	"""Text of the file PARTS."""
	with open(os.path.join(*parts), encoding="utf-8") as f:
		return f.read()


def put(path, data):
	"""Write DATA to PATH, creating its folder."""
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "w", encoding="utf-8") as f:
		f.write(data)


REGISTER = os.path.join(".claude", "skills", "compact-on-request", "hooks", "register.ts")


def put_mod(project, name="compact-on-request"):
	"""Write the files the provider looks for into PROJECT, the manifest under NAME; return the hook file."""
	root = os.path.join(project, ".claude", "skills", "compact-on-request")
	for rel, data in ((".claude-plugin/plugin.json", '{ "name": "%s" }' % name), ("hooks/hooks.json", "{}"), ("hooks/register.ts", "")):
		os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
		put(os.path.join(root, rel), data)
	return os.path.join(project, REGISTER)


class Providers(unittest.TestCase):
	"""The provider fields and the mod files of the package."""

	def test_only_claude_can_and_every_other_one_says_why(self):
		"""Claude compacts through its mod; every other provider keeps "" and a reason of its own."""
		P = tkit.load_path("selfc_providers", tkit.kit_path("providers", folder=SRC_KIT))
		default = None
		for prov in P.iter_providers():
			default = default or type(prov).__mro__[-2]
			if prov.NAME == "claude":
				self.assertEqual((prov.SELF_COMPACT, prov.SELF_COMPACT_REASON), ("mod", ""))
				self.assertEqual(prov.SELF_COMPACT_FILES, (("templates/smk-self-compact/compact-on-request", MOD, FILES),))
				continue
			if prov.NAME in ("gpt", "opencode", "copilot"):
				self.assertEqual(prov.SELF_COMPACT_REASON, "", prov.NAME)	# test-kit-self-compaction-hosts.py
				continue
			self.assertEqual((prov.SELF_COMPACT, prov.SELF_COMPACT_FILES), ("", ()), prov.NAME)
			self.assertNotEqual(prov.SELF_COMPACT_REASON, default.SELF_COMPACT_REASON, prov.NAME)
			self.assertRegex(prov.SELF_COMPACT_REASON, r"^(not possible|not needed|does not apply)", prov.NAME)
		self.assertEqual(default.SELF_COMPACT, "")
		self.assertRegex(default.SELF_COMPACT_REASON, "^not possible")

	def test_package_data_holds_every_mod_file(self):
		"""The wheel ships all files the installer copies."""
		patterns = json.loads(re.search(r"(?m)^session_master_kit = (\[.*\])$", text(ROOT, "pyproject.toml"))[1])
		shipped = {os.path.relpath(p, SRC_KIT).replace(os.sep, "/") for pat in patterns
		           for p in glob.glob(os.path.join(glob.escape(SRC_KIT), pat), recursive=True)}
		for rel in FILES:
			self.assertIn("templates/smk-self-compact/compact-on-request/" + rel, shipped)


class Hook(unittest.TestCase):
	"""The hint of main-context-hook.py and `master.py self-compaction`."""

	def setUp(self):
		"""A temporary project with a copy of the kit, a state folder and a master claim of session s1."""
		self.tmp = tempfile.mkdtemp(prefix="selfc-")
		self.addCleanup(shutil.rmtree, self.tmp, True)
		self.proj, self.state = os.path.join(self.tmp, "proj"), os.path.join(self.tmp, "state")
		os.makedirs(os.path.join(self.proj, "docs"))
		os.makedirs(self.state)
		tkit.copy_kit(os.path.join(self.proj, "session-master-kit"), SRC_KIT)
		self.env = {k: v for k, v in os.environ.items() if k not in ("CONTEXT_CAP_TOKENS", "MAIN_CONTEXT_OFF", "SESSION_MASTER_PROJECT_ID")}
		self.env.update(HOME=self.tmp, USERPROFILE=self.tmp, CLAUDE_PROJECT_DIR=self.proj, SESSION_MASTER_PROJECT_DIR=self.proj,
		                SESSION_MASTER_DIR=self.state, CLAUDE_MASTER_DIR=self.state, SESSION_MASTER_STATE_ROOT="", SESSION_MASTER_RAG_DIR="",
		                SESSION_MASTER_SERVER="off", SMK_QUOTA_CACHE_ONLY="1", MAIN_CONTEXT_HARD="200000")
		self.lock(name="boss", session_id="s1", fence_token=1)
		self.setting(True)
		self.mod = put_mod(self.proj)

	def lock(self, **fields):
		"""Write the master lock."""
		put(os.path.join(self.state, "master.json"), json.dumps(fields))

	def setting(self, on):
		"""Save the dashboard setting."""
		put(os.path.join(self.state, "general-settings.json"), json.dumps({"self_compaction": on}))

	def run_kit(self, script, *args, payload=None):
		"""Run a script of the project's kit; return its stdout."""
		rc, out, err = tkit.run_script(os.path.join(self.proj, "session-master-kit", script), *args, env=self.env, cwd=self.proj,
		                               stdin=json.dumps(payload) if payload is not None else "")
		self.assertEqual(rc, 0, err)
		return out

	def hints(self, tokens, **more):
		"""The hint lines the prompt hook adds for a transcript with TOKENS context."""
		return [line for line in self.context(tokens, **more).splitlines() if "compact at the next clean point" in line]

	def context(self, tokens, sid="s1", codex=False, **more):
		"""The context the prompt hook adds for a transcript with TOKENS context."""
		path = os.path.join(self.tmp, "t.jsonl")
		if codex:
			rows = [{"type": "session_meta", "payload": {"id": "c"}}, {"type": "turn_context", "payload": {"model": "gpt-5"}},
			        {"type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"input_tokens": tokens, "cached_input_tokens": 0}}}}]
		else:
			rows = [{"type": "assistant", "message": {"id": "m", "model": "claude-opus-5-5", "usage": {"input_tokens": tokens,
			         "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0, "output_tokens": 1}}}]
		put(path, "".join(json.dumps(r) + "\n" for r in rows))
		out = self.run_kit("main-context-hook.py", payload=dict({"session_id": sid, "transcript_path": path, "hook_event_name": "UserPromptSubmit"}, **more))
		context = json.loads(out)["hookSpecificOutput"]["additionalContext"] if out.strip() else ""
		return context

	def test_once_per_crossing(self):
		"""Nothing under 180k of 200k (20k stay for the notes); one hint at it; none while above; a fall below arms it again."""
		self.assertEqual(self.hints(179999), [])
		self.assertEqual(self.hints(180000), [HINT % (180, 200)])
		self.assertEqual(self.hints(190000), [])
		self.assertEqual(self.hints(90000), [])
		self.assertEqual(self.hints(185000), [HINT % (185, 200)])

	def test_share_of_the_limit(self):
		"""The threshold moves with the hard limit."""
		self.env["MAIN_CONTEXT_HARD"] = "400000"
		self.assertEqual(self.hints(371999), [])
		self.assertEqual(self.hints(372000), [HINT % (372, 400)])

	def test_armed_again_after_a_compaction(self):
		"""The compaction hook of the host arms the hint again, although the context is still above the share."""
		self.assertEqual(len(self.hints(185000)), 1)
		self.run_kit("master.py", "event-hook", payload={"session_id": "s1", "hook_event_name": "PostCompact", "trigger": "manual"})
		self.assertEqual(len(self.hints(185000)), 1)

	def test_only_with_the_setting(self):
		"""Off: no hint; switched on later: the hint comes."""
		self.setting(False)
		self.assertEqual(self.hints(185000), [])
		self.setting(True)
		self.assertEqual(len(self.hints(185000)), 1)

	def test_no_saved_value_is_on(self):
		"""No saved value: the command says "on" and the hint comes; not for a provider that cannot compact itself."""
		os.remove(os.path.join(self.state, "general-settings.json"))
		self.assertEqual(self.run_kit("master.py", "self-compaction").strip(), "on")
		self.env.update(CODEX_HOME=os.path.join(self.tmp, "no-codex"), CODEX_APP_SERVER="")	# no app server of the user
		self.assertEqual(self.hints(190000, codex=True), [])
		self.assertEqual(len(self.hints(190000)), 1)

	def test_only_with_the_mod(self):
		"""Claude Code without the mod's file: no marker, the reminder asks for /compact; with it, the marker."""
		config = os.path.join(self.proj, "session-master-kit", "session-master-config.json")
		put(config, json.dumps({"main_context": {"auto_compact": {"mode": "compact", "require_idle": False}}}))
		os.remove(self.mod)
		got = self.context(205000)
		self.assertIn("to type `/compact`", got)
		self.assertNotIn("[[compact now]]", got)
		put(self.mod, "")
		self.assertIn("end the answer with [[compact now]]", self.context(205000))

	def test_damaged_settings_file_is_off(self):
		"""A settings file that exists but cannot be read keeps self-compaction off, also over the configuration."""
		put(os.path.join(self.proj, "session-master-kit", "session-master-config.json"), '{"general_settings": {"self_compaction": true}}')
		for raw in ('{"self_compaction": false}}', "[]"):
			put(os.path.join(self.state, "general-settings.json"), raw)
			self.assertEqual(self.run_kit("master.py", "self-compaction").strip(), "off", raw)
			self.assertEqual(self.hints(185000), [], raw)
		os.remove(os.path.join(self.state, "general-settings.json"))
		os.mkdir(os.path.join(self.state, "general-settings.json"))	# cannot be opened
		self.assertEqual(self.run_kit("master.py", "self-compaction").strip(), "off")

	def test_mod_of_the_project(self):
		"""Looked up in the project, not the working folder; the reason names the whole path; a foreign mod does not count."""
		sub = os.path.join(self.proj, "docs")
		check = "import sys; sys.path.insert(0, sys.argv[1]); import master; from smk.session import home; print(home.P.get_provider('claude').self_compaction_problem())"
		def problem():
			"""Run the check in the test project and return its output."""
			rc, out, err = tkit.run_script("-c", check, os.path.join(self.proj, "session-master-kit"), env=self.env, cwd=sub)
			self.assertEqual(rc, 0, err)
			return out.strip()
		self.assertEqual(problem(), "")
		os.remove(self.mod)
		self.assertIn("(.claude/skills/compact-on-request/hooks/register.ts is missing)", problem())
		put_mod(self.proj)
		os.remove(os.path.join(os.path.dirname(self.mod), "hooks.json"))
		self.assertIn("hooks/hooks.json is missing", problem())
		put_mod(self.proj)
		with open(os.path.join(os.path.dirname(os.path.dirname(self.mod)), ".claude-plugin", "plugin.json"), "wb") as f:
			f.write(b'{ "name": "compact-on-request", "x": "\xff" }')	# not UTF-8
		self.assertIn("plugin.json is not the kit's", problem())
		put_mod(self.proj, "my-own-mod")
		self.assertIn("(.claude/skills/compact-on-request/.claude-plugin/plugin.json is not the kit's)", problem())

	def test_floor(self):
		"""The hint is not due under 100k, although the share of a low limit is reached."""
		self.env["MAIN_CONTEXT_HARD"] = "120000"
		self.assertEqual(self.hints(99999), [])
		self.assertEqual(self.hints(100000), [HINT % (100, 120)])

	def test_only_the_boolean_true(self):
		"""Any other saved value counts as off, for the hint and for the command."""
		for value in ("false", "yes", 1, [1], {"on": True}, None):
			self.setting(value)
			self.assertEqual(self.hints(185000), [], value)
			self.assertEqual(self.run_kit("master.py", "self-compaction").strip(), "off", value)

	def test_damaged_lock(self):
		"""A master.json that is not a lock: the hook still runs, without a hint."""
		for raw in ("{", "[]", '"boss"'):
			put(os.path.join(self.state, "master.json"), raw)
			got = self.context(205000)
			self.assertIn("CONTEXT 205k", got, raw)
			self.assertNotIn("[[compact now]]", got, raw)

	def test_reminder_at_the_hard_limit(self):
		"""A self-compacting master is told the marker and is asked for nothing, in both modes; everyone else reads the old line."""
		config = os.path.join(self.proj, "session-master-kit", "session-master-config.json")
		old = {"compact": "to type `/compact`", "new_session": "hand over now"}
		cases = (("on", True, {}, True), ("off", False, {}, False), ("other session", True, {"sid": "s9"}, False),
		         ("other provider", True, {"codex": True}, False))
		for mode, asks in old.items():
			put(config, json.dumps({"main_context": {"auto_compact": {"mode": mode, "require_idle": False}}}))
			for name, on, more, own in cases:
				with self.subTest(mode=mode, case=name):
					self.setting(on)
					got = self.context(205000, **more)
					line = next(x for x in got.splitlines() if x.startswith("CONTEXT "))
					self.assertEqual("[[compact now]]" in got, own, got)
					if own:
						self.assertIn("COMPACT NOW", line)
						self.assertIn("end the answer with [[compact now]]", line)
						for word in ("/compact", "ask the user", "hand over", "TIME TO COMPACT"):
							self.assertNotIn(word, got)
					elif "codex" not in more:
						self.assertIn(asks, line)
			# the reminder and the hint of one prompt are both shown
			self.setting(True)
			self.hints(90000)	# arms the hint again
			both = self.context(205000)
			self.assertIn("COMPACT NOW", both)
			self.assertIn("compact at the next clean point", both)

	def compact_setup(self, **more):
		"""Compact mode with `require_idle` as by default."""
		put(os.path.join(self.proj, "session-master-kit", "session-master-config.json"),
		    json.dumps({"main_context": {"auto_compact": dict({"mode": "compact", "ready_timeout": 86400}, **more)}}))	# waits for the answer

	def reminder(self, tokens=205000):
		"""(the whole hook context, its hard-limit line)."""
		got = self.context(tokens)
		return got, next(x for x in got.splitlines() if x.startswith("CONTEXT "))

	def test_put_off_by_what_compaction_could_spoil(self):
		"""A git operation or an unread post: the deferred note, no marker, no hint; afterwards both come."""
		self.compact_setup()
		merge = os.path.join(self.proj, ".git", "MERGE_HEAD")
		put(merge, "x")
		got, line = self.reminder()
		self.assertIn("compaction deferred: merge in progress.", line)
		self.assertNotIn("[[compact now]]", got)
		os.remove(merge)
		got, line = self.reminder()
		self.assertIn("COMPACT NOW", line)
		self.assertEqual(len([x for x in got.splitlines() if "next clean point" in x]), 1)
		self.run_kit("master.py", "post", "--from", "other", "a result")
		got, line = self.reminder()
		self.assertIn("compaction deferred: 1 unread inbox post(s).", line)
		self.assertNotIn("[[compact now]]", got)
		put(merge, "x")
		self.assertIn("compaction deferred: 1 unread inbox post(s); merge in progress.", self.reminder()[1])

	def test_running_processes_do_not_put_it_off(self):
		"""Running agents and processes and a just finished request defer a typed compaction, not the marker."""
		self.compact_setup(idle_seconds=10000)
		put(os.path.join(self.state, "procs.json"), json.dumps([{"kind": "agent", "agent": "job", "state": "RUNNING"}]))
		self.setting(False)
		self.assertIn("sub-agent(s) running", self.reminder()[1])
		self.setting(True)
		self.assertEqual(len(self.hints(185000)), 1)	# the hint comes although an agent runs
		self.assertIn("COMPACT NOW", self.reminder()[1])
		self.run_kit("master.py", "proc-add", "--from", "boss", str(os.getpid()), "a long run")
		put(os.path.join(self.tmp, "idle.jsonl"), json.dumps({"type": "assistant", "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
		    "message": {"id": "m", "model": "claude-opus-5-5", "usage": {"input_tokens": 1, "output_tokens": 1}}}) + "\n")
		args = ["master.py", "compact-ready", "--json", "--transcript", os.path.join(self.tmp, "idle.jsonl")]
		for more, words in (([], ("sub-agent(s) running", "registered process(es) running", "last activity")), (["--self"], ())):
			_, out, _ = tkit.run_script(os.path.join(self.proj, "session-master-kit", args[0]), *args[1:], *more, env=self.env, cwd=self.proj, stdin="")
			reasons = json.loads(out)["reasons"]
			self.assertEqual(json.loads(out)["facts"]["agents"], ["job"], more)	# every fact is reported, also with --self
			self.assertEqual(len(reasons), len(words), reasons)
			for word, reason in zip(words, reasons):
				self.assertIn(word, reason)

	def test_stale_handover_does_not_put_it_off(self):
		"""An old handover defers a typed compaction, not the marker: the reminder asks to rewrite it first."""
		self.compact_setup()
		handover = os.path.join(self.proj, "docs", "handover.md")
		put(handover, "old")
		os.utime(handover, (time.time() - 30 * 86400,) * 2)
		self.setting(False)
		self.assertIn("handover stale", self.reminder()[1])
		self.setting(True)
		self.assertIn("COMPACT NOW", self.reminder()[1])

	def test_no_marker_where_the_mod_does_not_act(self):
		"""Under 100k the reminder of a low limit is the usual one; the hook and the mod use one number."""
		self.env["MAIN_CONTEXT_HARD"] = "90000"
		self.compact_setup(require_idle=False)
		got, line = self.reminder(99999)
		self.assertIn("to type `/compact`", line)
		self.assertNotIn("[[compact now]]", got)
		self.assertIn("end the answer with [[compact now]]", self.reminder(100000)[1])
		mod = text(SRC_KIT, "templates", "smk-self-compact", "compact-on-request", "hooks", "register.ts")
		hook = text(SRC_KIT, "smk", "hooks", "main_context.py")
		self.assertEqual(int(re.search(r"MIN_TOKENS = ([\d_]+)", mod)[1]), int(re.search(r"HINT_MIN = (\d+)", hook)[1]))

	def test_only_the_holder_of_the_claim(self):
		"""No claim, a claim without name or session, another session: nothing. A claim by thread id counts."""
		for fields in ({}, {"session_id": "s1"}, {"name": "boss"}, {"name": "boss", "session_id": "s9"}):
			self.lock(**fields)
			self.assertEqual(self.hints(185000), [], fields)
		os.remove(os.path.join(self.state, "master.json"))
		self.assertEqual(self.hints(185000), [])
		self.lock(name="boss", thread_id="s1")
		self.assertEqual(len(self.hints(185000)), 1)

	def test_never_a_sub_agent(self):
		"""A call of a sub-agent of the master session gets no hint and does not use up the master's."""
		self.assertEqual(self.hints(185000, agent_id="a1"), [])
		self.assertEqual(len(self.hints(185000)), 1)

	def test_provider_without_a_call(self):
		"""A Codex master gets no hint; a Claude Code master at the same context does."""
		self.assertEqual(self.hints(190000, codex=True), [])
		self.assertEqual(len(self.hints(190000)), 1)

	def test_command(self):
		"""`self-compaction` prints the saved setting; the configuration's general settings are the default; help names it."""
		self.assertEqual(self.run_kit("master.py", "self-compaction").strip(), "on")
		self.setting(False)
		self.assertEqual(self.run_kit("master.py", "self-compaction").strip(), "off")
		os.remove(os.path.join(self.state, "general-settings.json"))
		self.assertEqual(self.run_kit("master.py", "self-compaction").strip(), "on")
		put(os.path.join(self.proj, "session-master-kit", "session-master-config.json"), '{"general_settings": {"self_compaction": false}}')
		self.assertEqual(self.run_kit("master.py", "self-compaction").strip(), "off")
		self.assertIn('"on" or "off"', self.run_kit("master.py", "help", "self-compaction"))

	def net(self, sid="s1"):
		"""What `master.py self-compaction --safety-net` prints for session SID."""
		return self.run_kit("master.py", "self-compaction", "--safety-net", "--session", sid).strip()

	def saved(self, **values):
		"""Write the dashboard's saved settings."""
		put(os.path.join(self.state, "general-settings.json"), json.dumps(values))

	def test_safety_net_command(self):
		"""The master session alone gets seconds and tokens: on by default, held within the limits, off with either switch."""
		self.env["MAIN_CONTEXT_HARD"] = "400000"
		self.assertEqual(self.net(), "3000 150000")
		self.assertEqual(self.net("another-session-of-the-project"), "off")
		self.assertEqual(self.run_kit("master.py", "self-compaction", "--safety-net").strip(), "off")
		for values, want in (({"safety_net_compaction_minutes": 20, "safety_net_compaction_tokens": 100000}, "1200 100000"),
		                     ({"safety_net_compaction_minutes": 1, "safety_net_compaction_tokens": 5}, "300 100000"),
		                     ({"safety_net_compaction_minutes": 90, "safety_net_compaction_tokens": 900000}, "3300 400000"),
		                     ({"safety_net_compaction_minutes": True, "safety_net_compaction_tokens": "many"}, "3000 150000"),
		                     ({"safety_net_compaction": False}, "off"), ({"safety_net_compaction": "yes"}, "off"),
		                     ({"self_compaction": False}, "off")):
			with self.subTest(values=values):
				self.saved(**values)
				self.assertEqual(self.net(), want)
		self.env["MAIN_CONTEXT_HARD"] = "80000"	# a hard limit below the usual least
		for values in ({}, {"safety_net_compaction_tokens": 100000}):
			self.saved(**values)
			self.assertEqual(self.net(), "3000 80000")
		self.env["MAIN_CONTEXT_HARD"] = "400000"
		os.remove(os.path.join(self.state, "general-settings.json"))
		put(os.path.join(self.proj, "session-master-kit", "session-master-config.json"), '{"general_settings": {"safety_net_compaction_minutes": 30}}')
		self.assertEqual(self.net(), "1800 150000")
		self.env["SMK_SAFETY_NET_SECONDS"] = "7"
		self.assertEqual(self.net(), "7 150000")
		self.lock()
		self.assertEqual(self.net(), "off")	# nobody is master

	def test_safety_net_record(self):
		"""The mod's record is one row of its own event, with the time the compaction began."""
		self.run_kit("master.py", "self-compact", "--provider", "claude", "--session", "s1", "--safety-net", "--started", "1000")
		with open(os.path.join(self.state, "compactions.jsonl"), encoding="utf-8") as f:
			row = json.loads(f.read())
		self.assertEqual((row["event"], row["provider"], row["session_id"], row["epoch_seconds"]), ("safety-net", "claude", "s1", 1000))
		for odd in ("\u00b2", "9" * 4400, "x"):	# no usable time: now
			self.run_kit("master.py", "self-compact", "--provider", "claude", "--session", "s1", "--safety-net", "--started", odd)
			with open(os.path.join(self.state, "compactions.jsonl"), encoding="utf-8") as f:
				self.assertLess(abs(json.loads(f.readlines()[-1])["epoch_seconds"] - time.time()), 300)


class Dashboard(unittest.TestCase):
	"""PATCH /settings and the Context window panel."""

	@classmethod
	def setUpClass(cls):
		"""One isolated dashboard."""
		F.build(data=False)
		F.write_jsonl(os.path.join(F.STATE, "session-stats.jsonl"), F.stats_rows())	# names the master's provider
		os.environ.update(F.ENV)
		cls.client = Client(F.KIT)
		cls.mod = put_mod(F.PROJ)
		cls.client.api.SNAPSHOT_MAX_AGE_S = 0

	def call(self, method, path, body=None):
		"""Return (status, data or error)."""
		headers = {"Content-Type": "application/json", "Origin": "http://127.0.0.1:8000"}
		status, _, raw = self.client.request(method, "/api/v2" + path, headers, json.dumps(body).encode() if body is not None else b"")
		reply = json.loads(raw)
		return status, reply.get("data", reply.get("error"))

	def panel(self):
		"""The setting of a freshly collected Context window panel."""
		status, data = self.call("GET", "/panels/context")
		self.assertEqual(status, 200, data)
		return data["context"]["self_compaction"]

	def without_net(self, got):
		"""The panel's switch without the safety net's part."""
		return {k: v for k, v in got.items() if k != "safety_net"}

	def test_safety_net_settings(self):
		"""On by default with 50 minutes and 150,000 tokens; saved values are shown; values outside the limits are refused."""
		put(self.mod, "")
		os.environ["MAIN_CONTEXT_HARD"] = "400000"
		self.addCleanup(os.environ.pop, "MAIN_CONTEXT_HARD", None)
		saved = os.path.join(F.STATE, "general-settings.json")
		self.file(saved, "{}")
		self.assertEqual(self.panel()["safety_net"], {"enabled": True, "minutes": 50, "tokens": 150000, "hard": 400000, "supported": True})
		body = {"safety_net_compaction": False, "safety_net_compaction_minutes": 5, "safety_net_compaction_tokens": 100000}
		status, data = self.call("PATCH", "/settings", body)
		self.assertEqual((status, {k: data[k] for k in body}), (200, body))
		self.assertEqual(self.panel()["safety_net"], {"enabled": False, "minutes": 5, "tokens": 100000, "hard": 400000, "supported": True})
		for key, value in (("safety_net_compaction", 1), ("safety_net_compaction_minutes", 4), ("safety_net_compaction_minutes", 56),
		                   ("safety_net_compaction_minutes", "20"), ("safety_net_compaction_tokens", 99999),
		                   ("safety_net_compaction_tokens", 400001), ("safety_net_compaction_tokens", True)):
			with self.subTest(key=key, value=value):
				self.assertGreaterEqual(self.call("PATCH", "/settings", {key: value})[0], 400)
		self.assertEqual(self.call("PATCH", "/settings", {"safety_net_compaction_tokens": 400000})[0], 200)
		self.assertEqual(self.panel()["safety_net"]["tokens"], 400000)
		os.environ["MAIN_CONTEXT_HARD"] = "80000"	# the value shown can be saved
		self.assertEqual([self.panel()["safety_net"][key] for key in ("tokens", "hard")], [80000, 80000])
		self.assertEqual([self.call("PATCH", "/settings", {"safety_net_compaction_tokens": n})[0] == 200 for n in (80000, 79999, 80001)], [True, False, False])
		os.environ["MAIN_CONTEXT_HARD"] = "400000"
		lock = os.path.join(F.STATE, "master.json")
		before = text(lock)
		self.addCleanup(put, lock, before)
		put(lock, json.dumps(dict(json.loads(before), provider="gpt")))
		self.assertFalse(self.panel()["safety_net"]["supported"])

	def test_safety_net_texts_of_the_page(self):
		"""The panel names the switch, its two numbers and why; the history names the kind."""
		page, code = (text(SRC_KIT, "assets", "v2", name) for name in ("index.html", "app.js"))
		block = page[page.index("data-safety-net"):page.index('x-for="advice in')]
		self.assertIn(':min="Math.min(100000, c().self_compaction.safety_net.hard)"', block)
		for words in ("Safety-net compaction", "twice the input price", 'min="5" max="55"', "quiet minutes", "tokens</label>"):
			self.assertIn(words, block)
		self.assertIn("'safety-net': 'Safety-net'", code)
		self.assertIn("'safety-net': 'safety-net'", code)

	def test_save_and_show(self):
		"""On by default; saved as a boolean; a provider without a call is reported with its reason."""
		os.remove(self.mod)
		self.assertIn("hooks/register.ts is missing", self.panel()["reason"])
		put(self.mod, "")
		codex = mock.patch.dict(os.environ, {"CODEX_HOME": os.path.join(F.STATE, "no-codex"), "CODEX_APP_SERVER": ""})
		codex.start()	# no app server of the user
		self.addCleanup(codex.stop)
		self.assertEqual(self.without_net(self.panel()), {"enabled": True, "supported": True, "reason": ""})
		status, data = self.call("PATCH", "/settings", {"self_compaction": True})
		self.assertEqual((status, data["self_compaction"]), (200, True))
		self.assertEqual(self.without_net(self.panel()), {"enabled": True, "supported": True, "reason": ""})
		status, _ = self.call("PATCH", "/settings", {"self_compaction": "yes"})
		self.assertGreaterEqual(status, 400)
		self.assertTrue(self.panel()["enabled"])
		lock = os.path.join(F.STATE, "master.json")
		saved = text(lock)
		self.addCleanup(put, lock, saved)
		put(lock, json.dumps(dict(json.loads(saved), provider="gpt")))
		got = self.panel()
		self.assertEqual((got["supported"], got["enabled"]), (False, True))
		self.assertIn("shared daemon", got["reason"])
		status, data = self.call("PATCH", "/settings", {"self_compaction": False})
		self.assertEqual((status, data["self_compaction"]), (200, False))

	def test_damaged_file_stays_off_after_a_save(self):
		"""The file written after a damaged one keeps the off, also after a refused save; a submitted value wins."""
		saved = os.path.join(F.STATE, "general-settings.json")
		self.file(saved, "{}")
		for raw, body, on in (('{"self_compaction": false}}', {"semantic_docs": False}, False), ("[]", {"semantic_docs": False}, False),
		                      ('{"self_compaction": false}}', {"semantic_docs": "no"}, False), ('{"self_compaction": false}}', {"self_compaction": True}, True)):
			put(saved, raw)
			self.call("PATCH", "/settings", body)
			self.assertIs(self.panel()["enabled"], on, (raw, body))
		for name in glob.glob(glob.escape(saved) + ".damaged-*"):
			os.remove(name)

	def test_every_writer_keeps_the_off(self):
		"""A damaged or non-object file holding a saved off: the file each writer leaves, or does not touch, still reads off."""
		saved = os.path.join(F.STATE, "general-settings.json")
		self.file(saved, "{}")
		setup = ("import sys; sys.path.insert(0, sys.argv[1]); import master; from smk.session import home; from pathlib import Path\n"
		         "from types import SimpleNamespace as N; from smk.usage import context_tuning as T, cache_ttl; from smk.install import installer\n")
		writers = {
			"context limits": "T.apply_role_limits(home.STATE, home.PROJECT, home.CONFIG, 'claude', {'agent': %s}, home.P)",
			"cache lifetime": "cache_ttl.apply(home.P, home.STATE, home.CONFIG, home.PROJECT, 'claude', {'agent': %s}, T.compact_config)",
			"install seed": "installer._seed_provider_settings(N(state=Path(home.STATE), root=Path(home.PROJECT), config={}))"}
		values = {"context limits": ("200000", "-1"), "cache lifetime": ("'1h'", "'2d'")}
		for name in ("route",) + tuple(writers):
			for case, raw in (("damaged", '{"self_compaction": false}}'), ("no object", "[]"), ("refused save", '{"self_compaction": false}}'), ("no file", None)):
				with self.subTest(writer=name, case=case):
					refused = case == "refused save"
					if raw is None:
						os.remove(saved)
					else:
						put(saved, raw)
					if name == "route":
						self.call("PATCH", "/settings", {"semantic_docs": "no" if refused else False})
					elif not (refused and name == "install seed"):	# the seed takes no value
						code = writers[name] % values[name][refused] if name in values else writers[name]
						rc, _, err = tkit.run_script("-c", setup + code, F.KIT, env=F.ENV, cwd=F.PROJ)
						self.assertEqual(rc != 0, refused, err)
					self.assertIs(self.panel()["enabled"], raw is None)
		for old in glob.glob(glob.escape(saved) + ".damaged-*"):
			os.remove(old)

	def test_save_is_locked_and_never_overwrites_an_unmovable_damaged_file(self):
		"""The write happens under the file's lock; a damaged file that cannot be copied aside refuses the save and stays as it is."""
		saved = os.path.join(F.STATE, "general-settings.json")
		self.file(saved, "{}")
		code = ("import sys, contextlib; sys.path.insert(0, sys.argv[1]); import master; from smk.session import home\n"
		        "from smk.providers import models as M; from smk.base import platform_compat as PC\n"
		        "files, held, seen = PC.state_files(), [], []; locked, write = files.locked, M.write_atomic\n"
		        "keep = M.copy_damaged\n"
		        "@contextlib.contextmanager\n"
		        "def lock(path, *a, **k):\n"
		        "\twith locked(path, *a, **k) as got:\n\t\theld.append(path); yield got; held.remove(path)\n"
		        "files.locked, M.write_atomic = lock, lambda path, data: (seen.append(path in held), write(path, data))\n"
		        "M.update_saved_settings(home.STATE, lambda d: d); assert seen == [True], seen\n"
		        "path = %r; open(path, 'w').write('{broken'); M.copy_damaged = lambda p: None\n"
		        "try:\n\tM.update_saved_settings(home.STATE, lambda d: d)\n"
		        "except OSError as ex:\n\tassert 'cannot be copied aside' in str(ex), ex\n"
		        "else:\n\traise AssertionError('saved over a damaged file')\n"
		        "assert open(path).read() == '{broken'\n"
		        "from smk.dashboard import settings as S\n"
		        "M.copy_damaged = keep; ok, out = S._save_general_settings(semantic_docs=False)\n"
		        "assert ok and 'kept as general-settings.json.damaged-' in out['warning'], out") % saved
		rc, _, err = tkit.run_script("-c", code, F.KIT, env=F.ENV, cwd=F.PROJ)
		self.assertEqual(rc, 0, err)

	def file(self, path, data):
		"""Replace PATH for this test; the old content (or no file) comes back after it."""
		if os.path.exists(path):
			self.addCleanup(put, path, text(path))
		else:
			self.addCleanup(os.remove, path)
		put(path, data)

	def test_only_the_boolean_true(self):
		"""A saved value that is no boolean reads as off, in the settings and in the panel."""
		saved = os.path.join(F.STATE, "general-settings.json")
		for value in ("yes", 1, "false"):
			self.file(saved, json.dumps({"self_compaction": value}))
			self.assertFalse(self.panel()["enabled"], value)
			_, data = self.call("PATCH", "/settings", {"suggest_doc_consolidations": True})
			self.assertIs(data["self_compaction"], False, value)

	def test_provider_of_the_master(self):
		"""The lock's provider, else the one of the master's statistics row; aliases count; an unknown one gets the default."""
		lock, stats = os.path.join(F.STATE, "master.json"), os.path.join(F.STATE, "session-stats.jsonl")
		held = {k: v for k, v in json.loads(text(lock)).items() if k not in ("provider", "session_id", "thread_id")}
		codex = mock.patch.dict(os.environ, {"CODEX_HOME": os.path.join(F.STATE, "no-codex"), "CODEX_APP_SERVER": ""})
		codex.start()	# no app server of the user
		self.addCleanup(codex.stop)
		rows = text(stats)
		row = dict(json.loads(rows.splitlines()[0]), provider="gpt", session="last-one")
		for name, fields, extra, supported in (("alias", {"provider": "codex"}, "", False), ("unknown", {"provider": "nosuch"}, "", True),
		                                       ("row", {}, json.dumps(row) + "\n", False), ("neither", {}, "", True)):
			with self.subTest(name):
				self.file(lock, json.dumps(dict(held, **fields)))
				self.file(stats, rows + extra)
				got = self.panel()
				self.assertEqual(got["supported"], supported)
				self.assertEqual("shared daemon" in got["reason"], not supported)

	def test_checkbox_code(self):
		"""setSelfCompaction saves what the box shows, updates the panel, and reverts the box when the save fails."""
		node = shutil.which("node")
		if not node:
			self.skipTest("node is not installed")
		code = text(SRC_KIT, "assets", "v2", "app.js")
		method = code[code.index("async setSelfCompaction(box)"):code.index("async setSemanticSearch(")]
		script = """
const page = ({ %s });
(async () => {
  const out = [];
  for (const [checked, ok, hasPanel] of [[true, true, true], [false, true, true], [true, false, true], [false, false, true], [true, true, false]]) {
    const panel = { context: { self_compaction: { enabled: !checked } } }, box = { checked }, sent = [];
    page.d = () => hasPanel ? panel : undefined;
    page.settings = async (body) => { sent.push(body); return ok ? { ...body } : null; };
    await page.setSelfCompaction(box);
    out.push([sent, box.checked, panel.context.self_compaction.enabled]);
  }
  process.stdout.write(JSON.stringify(out));
})();
""" % method
		run = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=300)
		self.assertEqual(run.returncode, 0, run.stderr)
		body = lambda on: [{"self_compaction": on}]
		# [saved, box after it, panel state after it]; the panel started with the opposite of the click
		self.assertEqual(json.loads(run.stdout), [[body(True), True, True], [body(False), False, False], [body(True), False, False],
		                                          [body(False), True, True], [body(True), True, False]])

	def test_page(self):
		"""The panel has the checkbox, greyed out without a call, with the reason."""
		page = text(SRC_KIT, "assets", "v2", "index.html")
		block = page[page.index("data-self-compaction"):page.index("Settings differ from the recommended ones")]
		for part in (':checked="c().self_compaction.supported && c().self_compaction.enabled"', ':disabled="busy || !c().self_compaction.supported"',
		             '@change="setSelfCompaction($event.target)"', ">Self-compaction</span>",
		             'x-show="!c().self_compaction.supported" x-text="c().self_compaction.reason"'):
			self.assertIn(part, block)
		self.assertIn('<template x-if="c().self_compaction">', page)


class Installer(unittest.TestCase):
	"""The mod next to the generated Claude skill."""

	def setUp(self):
		"""An empty project and home; the installer of this kit."""
		tmp = tempfile.TemporaryDirectory(prefix="selfc-inst-")
		self.addCleanup(tmp.cleanup)
		self.target, self.home = os.path.join(tmp.name, "p"), os.path.join(tmp.name, "h")
		os.makedirs(self.target)
		os.makedirs(self.home)
		env = mock.patch.dict(os.environ, HOME=self.home, USERPROFILE=self.home)
		env.start()
		self.addCleanup(env.stop)
		self.I = tkit.load_path("selfc_installer", tkit.kit_path("installer", folder=SRC_KIT))
		tkit.load_path("selfc_master", tkit.kit_path("master", folder=SRC_KIT))

	def install(self, dry=False):
		"""Run the skill step; return its output."""
		out = io.StringIO()
		with contextlib.redirect_stdout(out):
			self.I.install_provider_handover_skills(self.target, dry=dry)
		return out.getvalue()

	def only(self, provider):
		"""Limit the takeover skills to PROVIDER."""
		put(os.path.join(self.target, "session-master-kit", "session-master-config.json"), json.dumps({"takeover_skills": [provider]}))

	def mod(self, rel):
		"""Path of the mod file REL in the project."""
		return os.path.join(self.target, MOD, rel)

	def same(self):
		"""Every mod file equals the kit's."""
		for rel in FILES:
			self.assertEqual(text(self.mod(rel)), text(SRC_KIT, "templates", "smk-self-compact", "compact-on-request", rel), rel)

	def test_fresh_install_and_second_run(self):
		"""A dry run writes nothing; the install creates one copy; the next run reports nothing."""
		self.assertIn("would create " + MOD + "\n", self.install(dry=True))
		self.assertFalse(os.path.exists(os.path.join(self.target, ".claude")))
		self.assertIn("\ncreate " + MOD + "\n", "\n" + self.install())
		self.same()
		self.assertNotIn(MOD, self.install())
		self.assertEqual(sorted(os.listdir(os.path.join(self.target, ".claude", "skills"))), ["compact-on-request", "handover-session-master", "handover-session-master-emergency"])
		self.assertFalse(os.path.exists(os.path.join(self.home, MOD)))

	def test_not_without_claude(self):
		"""A project that uses another provider gets no mod; with Claude it does."""
		self.only("gpt")
		self.install()
		self.assertFalse(os.path.exists(os.path.join(self.target, MOD)))
		self.only("claude")
		self.install()
		self.same()

	def test_older_copy_is_updated(self):
		"""A copy already at the place is updated in place, also without a generated skill; other files stay."""
		self.only("gpt")
		put(self.mod(".claude-plugin/plugin.json"), '{ "name": "compact-on-request", "version": "0.2.0" }')
		put(self.mod("notes.txt"), "mine")
		self.assertIn("would update " + MOD, self.install(dry=True))
		self.assertFalse(os.path.exists(self.mod("hooks/register.ts")))
		self.assertIn("update " + MOD, self.install())
		self.same()
		self.assertEqual(text(self.mod("notes.txt")), "mine")

	def test_foreign_folder_stays(self):
		"""Another plugin at that place is left alone."""
		put(self.mod(".claude-plugin/plugin.json"), '{ "name": "other" }')
		self.assertIn("kept    %s (not the kit's compact-on-request" % MOD, self.install())
		self.assertEqual(os.listdir(os.path.join(self.target, MOD)), [".claude-plugin"])
		self.assertEqual(text(self.mod(".claude-plugin/plugin.json")), '{ "name": "other" }')

	@unittest.skipIf(os.name == "nt", "symbolic links need a privilege on Windows")
	def test_linked_file_stays(self):
		"""A linked file of the copy is not written through."""
		outside = os.path.join(self.home, "register.ts")
		put(outside, "mine")
		put(self.mod(".claude-plugin/plugin.json"), '{ "name": "compact-on-request" }')
		os.makedirs(self.mod("hooks"))
		os.symlink(outside, self.mod("hooks/register.ts"))
		self.assertIn("kept    %s/hooks/register.ts (link)" % MOD, self.install())
		self.assertEqual(text(outside), "mine")

	def test_skill_already_there(self):
		"""A project that got the skill from an earlier version gets the mod too."""
		self.install()
		shutil.rmtree(os.path.join(self.target, MOD))
		self.assertIn("create " + MOD, self.install())
		self.same()

	@unittest.skipIf(os.name == "nt", "symbolic links need a privilege on Windows")
	def test_broken_link_at_the_place(self):
		"""A link that leads nowhere stays, is reported and nothing is written, also without a generated skill."""
		self.only("gpt")
		place = os.path.join(self.target, MOD)
		os.makedirs(os.path.dirname(place))
		os.symlink(os.path.join(self.home, "gone"), place)
		self.assertIn("kept    " + MOD, self.install())
		self.assertTrue(os.path.islink(place))
		self.assertFalse(os.path.exists(place))

	def test_no_mod_in_the_home_pass(self):
		"""The migration of an old home skill brings no mod to the home folder."""
		put(os.path.join(self.home, ".claude", "skills", "session-master-handover", "SKILL.md"),
		    "---\n---\n%s 1.0.0; edits may be replaced on kit upgrade. -->\n" % self.I.PROVIDER_SKILL_MARK)
		self.install()
		self.assertTrue(os.path.isfile(os.path.join(self.home, ".claude", "skills", "handover-session-master", "SKILL.md")))
		self.assertFalse(os.path.exists(os.path.join(self.home, MOD)))
		self.same()


if __name__ == "__main__":
	unittest.main(verbosity=1, failfast=True)
