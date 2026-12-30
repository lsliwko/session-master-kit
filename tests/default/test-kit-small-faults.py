#!/usr/bin/env python3
"""Small faults of the ledger, the queue, the topic exports, the waiting hooks, the run registry, the batch install, the local model
errors and the prompt checks. A temporary project holds all files. Usage: python3 -I test-kit-small-faults.py"""
import atexit, contextlib, io, json, os, shutil, sys, tempfile, unittest, urllib.error
from types import SimpleNamespace
from unittest import mock
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import kit as tkit  # noqa: E402
sys.path.pop(0)

TMP = os.path.realpath(tempfile.mkdtemp(prefix="kitsmall-"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
for _name in [n for n in os.environ if n.startswith(("SESSION_MASTER_", "CLAUDE_", "MASTER_", "CODE_SEARCH_"))]:
	del os.environ[_name]
os.environ.update(SESSION_MASTER_STATE_ROOT=os.path.join(TMP, "cache"), SESSION_MASTER_PROJECT_DIR=TMP, SESSION_MASTER_SERVER="off",
                  SESSION_MASTER_DIR=os.path.join(TMP, "state"), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1",
                  SMK_SEARCH_NO_METRICS="1", MASTER_LEDGER_FILE=os.path.join(TMP, "ledger.jsonl"))
os.makedirs(os.path.join(TMP, "state"))
MASTER = tkit.load("master")
question_topics = MASTER._submod("question_topics")
from smk.agents import prompt_order, registry  # noqa: E402
from smk.base.errors import KitError  # noqa: E402
from smk.hooks import main_context  # noqa: E402
from smk.jobqueue import agent_job, store  # noqa: E402
from smk.ledger import entries, records  # noqa: E402
from smk.search import helper_llm  # noqa: E402
from smk.session import home, running, server_client  # noqa: E402
from smk.upkeep import batch_run  # noqa: E402


class Summary(unittest.TestCase):
	"""A thread summary as written before it noted that only an answer had made the question a conversation."""

	def closing(self, *turns):
		values = {"Q1": {"starter": "master", "chat": True, "turn": "closed", "last": len(turns), "revision": len(turns)}}
		values.update({"Q1/%d" % (i + 1): turn for i, turn in enumerate(turns)})
		for number, (action, body) in enumerate((("reopen", {}), ("answer", {}))):
			put = {}
			records._question(SimpleNamespace(n=number, versions={k: 1 for k in values}), put,
			                  lambda k: dict(put.get(k) or values.get(k) or {}), "Q1", action, dict(body, order=[number, 0]))
			values.update(put)
		return values["Q1"]["turn"]

	def test_reopened_after_a_staying_answer_closes_with_the_next_one(self):
		self.assertEqual(self.closing({"turn": "add"}, {"turn": "answer", "stays": True}), "closed")

	def test_a_real_conversation_stays_one(self):
		for turn in ({"turn": "followup"}, {"turn": "reply", "ask": True}):
			with self.subTest(turn):
				self.assertEqual(self.closing({"turn": "add"}, turn, {"turn": "answer", "stays": True}), "master")


class Queue(unittest.TestCase):
	def add(self, state_dir):
		def change(state):
			number = state["next"]
			row = agent_job._row("agent", "Held", 1, {"job": "held%d" % number, "brief": "brief", "sha": "a" * 64,
			                                        "providers": ["gpt"], "fence": 1, "held": {"by": "hand"}})
			state["jobs"].append(dict(row, id=number, state_dir=state_dir, only=[]))
			state["next"] += 1
			return number
		return store.update(change)

	def test_a_hand_hold_is_released_only_by_its_installation(self):
		other, own = self.add(os.path.join(TMP, "other-state")), self.add(home.STATE)
		with self.assertRaisesRegex(ValueError, "another installation"):
			store.action("release", other)
		self.assertIn("released", store.action("release", own))
		self.assertEqual(store.job(store.load(), other)["start"]["held"], {"by": "hand"})


class Exports(unittest.TestCase):
	def test_a_question_without_an_export_reads_only_its_own_thread(self):
		events = [{"kind": "q", "id": 1, "event": "add", "title": "a", "text": "b", "topic": "mine", "project": "p"}]
		threads = MASTER._submod("ledger").question_threads
		ledger = SimpleNamespace(all_events=lambda heads: events, question_threads=threads)
		rows = {question_topics._index(("p", "unrelated")): {"enabled": True}}
		with mock.patch.object(question_topics, "_load", lambda: rows), mock.patch.object(question_topics.M, "_submod", lambda k: ledger), \
		     mock.patch.object(question_topics, "_threads", side_effect=AssertionError("all threads read")):
			self.assertEqual(question_topics.show(1), "")

	def test_the_ledger_offers_the_read_of_one_thread(self):
		self.assertTrue(callable(getattr(MASTER._submod("ledger"), "all_events", None)))


class WaitingHook(unittest.TestCase):
	def test_a_queued_hook_names_its_project(self):
		hook_client = tkit.load("hook_client")
		body = os.path.join(TMP, "body")
		tkit.write(body, "{}")
		from smk.hooks import served
		name = sorted(n for n in served.QUEUED if n not in served.GUARDS)[0]
		env = {k: v for k, v in os.environ.items() if k != "SESSION_MASTER_PROJECT_DIR"}
		with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(hook_client, "_wait_for_server", lambda *a: None), \
		     mock.patch.object(hook_client, "_kit_loader", lambda: SimpleNamespace(install=lambda: None)), \
		     contextlib.redirect_stderr(io.StringIO()):
			self.assertEqual(hook_client.main([name, "f" * 32, body]), 0)
		folder = server_client.waiting_dir(home.STATE)
		with open(os.path.join(folder, sorted(os.listdir(folder))[-1]), encoding="utf-8") as f:
			self.assertEqual(json.load(f)["env"].get("SESSION_MASTER_PROJECT_DIR"), home.PROJECT)


class Registry(unittest.TestCase):
	def test_linking_a_task_keeps_the_first_request(self):
		status = os.path.join(TMP, "docs", "agent-status", "linked.md")
		first = {"written": 1, "read": 2}
		os.makedirs(os.path.dirname(running.PROCS), exist_ok=True)
		running.write_procs([{"kind": "agent", "agent": "linked", "owner": "o", "run_id": "r1", "agent_run": True, "status": status,
		                      "what": "w", "first_request": first}])
		with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
			entry = registry.agent_add("o", "linked", "w", status, tasks=[1], quiet=True, by="agent-hook")
		self.assertEqual(entry.get("first_request"), first)


class Install(unittest.TestCase):
	def test_batch_install_writes_under_the_lock_of_the_project(self):
		held, seen = [], []

		@contextlib.contextmanager
		def lock(target):
			held.append(target)
			try:
				yield
			finally:
				held.pop()
		copies = SimpleNamespace(copy_info=lambda job: {"base": "b", "manifest": {"files": {}}}, scan_changes=lambda info: [],
		                         changes_sha=lambda changes: "s", MergeStop=KitError,
		                         target_lock=lock, plan_merge=lambda *a: ([], "clean", None), apply_actions=lambda *a: seen.append(list(held)))
		with mock.patch.object(batch_run, "_batch", lambda *a: {"project": "home", "passed_sha": "b:s"}), \
		     mock.patch.object(batch_run, "_copies", lambda: copies), mock.patch.object(batch_run, "source_of", lambda p: TMP), \
		     mock.patch.object(batch_run, "_sha", lambda job: "s"), mock.patch.object(batch_run, "_change", lambda *a: None):
			batch_run.install("1")
		self.assertEqual(seen, [[TMP]])


class MissingModel(unittest.TestCase):
	def error(self, code, body):
		def fail(*a, **k):
			raise urllib.error.HTTPError("u", code, "no", {}, io.BytesIO(body))
		with mock.patch("urllib.request.urlopen", fail), self.assertRaises(helper_llm.HelperError) as cm:
			helper_llm._http("POST", "/api/chat", {"url": "http://127.0.0.1:1", "base_url": "http://127.0.0.1:1", "host": ""}, {}, timeout=1)
		return str(cm.exception)

	def test_a_missing_model_is_no_missing_endpoint(self):
		ollama = helper_llm._http_provider()
		missing = self.error(404, b'{"error": "model \\"echo_sample\\" not found"}')
		self.assertFalse(ollama._no_endpoint(helper_llm.HelperError(missing)), missing)
		self.assertNotIn("echo_sample", missing)
		for body in (b"404 page not found", b"Model server: route /api/chat not found", b'{"error": "Model server: route /api/chat not found"}', b'["model"]', b"\xff", b""):
			self.assertTrue(ollama._no_endpoint(helper_llm.HelperError(self.error(404, body))), body)
		for body in (b'{"error": "model \'a:7b\' not found, try pulling it first"}', b'{"error": {"message": "The model `a` does not exist", "code": "model_not_found"}}',
		             b'{"error": {"message": "The model `a` does not exist"}}'):
			self.assertFalse(ollama._no_endpoint(helper_llm.HelperError(self.error(404, body))), body)


class Imported(unittest.TestCase):
	RAW = "### T1 | a\n- Added: 2026-01-01\n- Task: first\n  second\n- Status: open (2026-01-01)\n"

	def view(self, *changes):
		put = {}
		records._task(put, {}, "T1", "add", {"title": "a", "text": "first", "raw": self.RAW, "imported": True})
		for body in changes:
			records._task(put, put["T1"], "T1", "set", dict(body))
		return entries._raw_with_edits("t", put["T1"])

	def test_edited_back_to_the_first_line_drops_the_continuation(self):
		self.assertNotIn("second", self.view({"text": "other"}, {"text": "first"}))

	def test_an_unedited_entry_stays_verbatim(self):
		self.assertEqual(self.view(), self.RAW)
		self.assertEqual(self.view({"title": "a"}), self.RAW)


class WorkFolder(unittest.TestCase):
	def refusal(self, head):
		return prompt_order.check(head + "\nRead docs/hard-rules.md first.\n", "t12-fix")[0]

	def test_a_source_path_is_no_work_folder(self):
		for head in ("Review smk/agents/briefs.py.", "Start with tools/agents/claude-agent.sh.", "See kit\\agents\\launch.py."):
			self.assertEqual(self.refusal(head), "", head)

	def test_a_windows_work_folder_is_refused(self):
		for head in ("WORK DIR: C:\\p\\.smk\\agents\\t9", "WORK DIR: /p/.smk/agents/t9.2", "Read /p/.smk/agents/t9.md/log.json", "Read /p/agents/t9.py-2/input"):
			self.assertIn("a work folder", self.refusal(head), head)


class Notice(unittest.TestCase):
	def test_a_handoff_before_the_guard_leaves_the_old_session_without_notice(self):
		owner = [True, False]	# master at the first look, no longer under the guard
		inbox = os.path.join(main_context.STATE, "master-inbox.jsonl")
		os.makedirs(main_context.STATE, exist_ok=True)
		tkit.write(inbox, json.dumps({"ts": "", "from": "x", "text": "hello", "pid": None}) + "\n")
		state_files = main_context.P.PC.state_files()
		taken = []

		@contextlib.contextmanager
		def locked(*a, **k):
			taken.append(True)
			yield
		with mock.patch.object(main_context, "_is_master_session", lambda s: not taken), mock.patch.object(state_files, "locked", locked):
			self.assertIsNone(main_context.unread_inbox_notice("old"))


if __name__ == "__main__":
	unittest.main()
