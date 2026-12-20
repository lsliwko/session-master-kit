"""Socket-free checks for author read receipts, including an intervening ledger write."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashfix as F
from dash_request import Client


class QuestionRead(unittest.TestCase):
	"""Read receipts of questions through the CLI, the dashboard REST API and the ledger."""
	@classmethod
	def setUpClass(cls):
		"""Copy the kit into a fixture folder with a second project and open a client on it."""
		shutil.copytree(Path(F.SRC) / "session-master-kit", F.KIT,
		                ignore=shutil.ignore_patterns("__pycache__", ".state", "plugins"))
		Path(F.ENV["HOME"]).mkdir()
		(Path(F.TMP) / "other").mkdir()
		(Path(F.KIT) / "session-master-config.json").write_text(
			json.dumps(dict(F.CONFIG, project_name="Fixture", projects={"other": {"folder": "../other"}})),
			encoding="utf-8")
		F.write_jsonl(F.ENV["MASTER_LEDGER_FILE"], [])
		os.environ.update(F.ENV)
		cls.client = Client(F.KIT)
		cls.ledger = cls.client.api.D.M._submod("ledger")

	def request(self, path, body=None, status=200, method=None):
		"""Send a request to the dashboard API, assert the status and return the data or error payload."""
		code, _, raw = self.client.request(method or ("GET" if body is None else "PATCH"), "/api/v2" + path,
			{"Content-Type": "application/json", "Origin": "http://127.0.0.1:8000"},
			b"" if body is None else json.dumps(body).encode())
		self.assertEqual(code, status, raw)
		return json.loads(raw)["data" if code < 400 else "error"]

	def test_busy_dashboard(self):
		"""A queued question must not start a writer after the caller gets a busy response."""
		api = self.client.api
		handle, lock = api.handle, Mock()
		lock.acquire.return_value = False
		def busy(handler, method, ctx):
			"""Invoke the API handler with a write lock that cannot be acquired."""
			return handle(handler, method, dict(ctx, write_lock=lock))
		with patch.object(api, "handle", busy), patch.object(subprocess, "run") as run:
			error = self.request("/questions", {"text": "Waiting"}, 503, "POST")
			self.assertEqual(error["code"], "busy")
			lock.acquire.assert_called_once_with(timeout=2)
			lock.release.assert_not_called()
			run.assert_not_called()

	def test_cached_question_answer(self):
		"""A real child can reuse the dashboard's facts, without exposing them on the command line."""
		api = self.client.api
		module = self.ledger.api.fact_cache
		cache = module.Cache()
		self.addCleanup(cache.close)
		handle, run = api.handle, subprocess.run
		n = self.ledger.q_add("Proceed?", title="Cache")
		path = f"/questions/{n}"

		def request(handler, method, ctx):
			"""Provide the cache normally owned by the HTTP server."""
			return handle(handler, method, dict(ctx, fact_cache=cache))

		def writer(args, **kwargs):
			"""Fail the subprocess if it rebuilds the initial facts instead of reading them."""
			self.assertEqual(json.loads(kwargs["input"])[-1]["fact_cache"], list(cache.descriptor()))
			self.assertNotIn(cache.descriptor()[1], str(args))
			args = list(args)
			probe = """
    from smk.ledger import records
    original = records.active
    def project(state, *args, **kw):
        assert state.n > %d
        return original(state, *args, **kw)
    records.active = project
""" % self.ledger.api.fact_cache.revisions.load(F.ENV["MASTER_LEDGER_FILE"]).n
			args[3] = args[3].replace("    if action == 'answer':", probe + "    if action == 'answer':")
			return run(args, **kwargs)

		with patch.object(api, "handle", request), patch.object(module, "_ram_directory", return_value=None):
			self.assertTrue(self.request(path)["open"])
			self.assertIsNotNone(cache.descriptor())
			with patch.object(subprocess, "run", side_effect=writer) as child:
				self.request(path + "/answer", {"answer": "Yes", "revision": 1}, method="POST")
				child.assert_called_once()
			self.assertFalse(self.request(path)["open"])

	def test_shared_object_cache_panel(self):
		"""Inspect only this dashboard's live, temporary cache, including its first write and shutdown."""
		api = self.client.api
		module = self.ledger.api.fact_cache
		cache = module.Cache()
		self.addCleanup(cache.close)
		handle = api.handle
		name = "shared_objects_cache.sqlite"
		detail = "/sqlite/databases/" + name
		n = self.ledger.q_add("Private cache payload?", title="Cache")

		def request(handler, method, ctx):
			"""Provide the cache normally owned by the HTTP server."""
			return handle(handler, method, dict(ctx, fact_cache=cache))

		with patch.object(api, "handle", request), patch.object(module, "_ram_directory", return_value=None):
			panel = self.request("/panels/sqlite")
			path, secret = cache.descriptor()
			self.assertEqual(Path(path).name, name)
			row, = [db for db in panel["dbs"] if db["name"] == name]
			self.assertTrue(row["shared"])
			self.assertEqual(row["total_rows"], 0)
			self.assertEqual(row["size_bytes"], Path(path).stat().st_size)
			self.assertNotIn("tables", row)
			Path(path).with_name("unrelated.sqlite").touch()
			self.request(f"/questions/{n}")
			summary = self.request("/panels?ids=sqlite&project=other")["panels"]["sqlite"]["data"]
			self.assertEqual(summary["db_count"], len(summary["dbs"]))
			self.assertEqual(summary["total_rows"], sum(db["total_rows"] for db in summary["dbs"]))
			row, = [db for db in summary["dbs"] if db["name"] == name]
			self.assertEqual(row["total_rows"], 1)
			info = self.request(detail + "?project=home")
			self.assertEqual(info["tables"], [{"name": "facts", "rows": 1}])
			self.assertIn("ledger", info["description"])
			self.assertNotIn(secret, str((summary, info)))
			self.assertNotIn("Private cache payload", str((summary, info)))
			self.request("/sqlite/databases/unrelated.sqlite", status=404)
			cache.close()
			self.assertFalse(Path(path).exists())
			self.request(detail, status=404)

	def test_busy_writer(self):
		"""Expire the guard wait in the real writer without a timed race or a real delay."""
		run = subprocess.run
		def blocked(args, **kwargs):
			"""Inject a lock timeout into the writer subprocess without waiting."""
			probe = """
from smk.session import locking
def busy(*args, **kwargs):
    assert 0 < locking.LOCK_WAIT < 20
    raise locking.PC.state_files().LockTimeout("busy")
locking.lock_ex = busy
"""
			args = list(args)
			args[3] = args[3].replace("import master\n", "import master\n" + probe)
			return run(args, **kwargs)
		ledger = Path(F.ENV["MASTER_LEDGER_FILE"])
		before = ledger.read_bytes()
		with patch.object(subprocess, "run", side_effect=blocked) as writer:
			error = self.request("/questions", {"text": "Draft"}, 503, "POST")
			self.assertEqual(error["code"], "busy")
			writer.assert_called_once()
		self.assertEqual(ledger.read_bytes(), before)

	def test_unconfirmed_save(self):
		"""A timeout without a receipt must not encourage a duplicate ask."""
		with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("writer", 20)) as run:
			error = self.request("/questions", {"text": "Draft"}, 503, "POST")
			self.assertIn("outcome unknown", error["message"])
			run.assert_called_once()

	def test_writer_exits_without_reply(self):
		"""Neither a clean exit nor diagnostic output confirms an answer without a receipt."""
		n = self.ledger.q_add("Choose", title="Interrupted")
		ledger = Path(F.ENV["MASTER_LEDGER_FILE"])
		before = ledger.read_bytes()
		for code, out in ((0, ""), (1, ""), (-9, ""), (0, "diagnostic")):
			proc = subprocess.CompletedProcess([], code, out, "")
			with self.subTest(code=code, out=out), patch.object(subprocess, "run", return_value=proc) as writer:
				error = self.request(f"/questions/{n}/answer", {"answer": "Yes", "revision": 1}, 503, "POST")
				self.assertIn("outcome unknown", error["message"])
				writer.assert_called_once()
				self.assertEqual(ledger.read_bytes(), before)

	def test_writer_receipt_question(self):
		"""The receipt identifies a new question and must match an existing question."""
		n = self.ledger.q_add("Choose", title="Receipt")
		def wrong_id(args, **kwargs):
			"""Return a ticket for a different question from the one in the response."""
			ticket = json.loads(kwargs["input"])[0]
			return subprocess.CompletedProcess(args, 0, json.dumps({"question_id": n}), f"{ticket}:{n + 1}\n")
		with patch.object(subprocess, "run", side_effect=wrong_id):
			error = self.request(f"/questions/{n}/answer", {"answer": "Yes", "revision": 1}, 503, "POST")
			self.assertIn("outcome unknown", error["message"])
			self.assertEqual(self.request("/questions", {"text": "New"}, 201, "POST")["question_id"], n + 1)

	def test_timeout_after_publication(self):
		"""Only the flushed receipt from this writer survives loss of the final response."""
		run = subprocess.run
		def interrupted(args, **kwargs):
			"""Run the writer successfully, then simulate a timeout carrying its stderr receipt."""
			proc = run(args, **kwargs)
			self.assertEqual(proc.returncode, 0, proc.stderr)
			raise subprocess.TimeoutExpired(args, kwargs["timeout"], stderr=proc.stderr.encode())
		ledger = Path(F.ENV["MASTER_LEDGER_FILE"])
		before = ledger.read_bytes().splitlines()
		with patch.object(subprocess, "run", side_effect=interrupted) as writer:
			result = self.request("/questions", {"text": "Once only"}, 201, "POST")
			writer.assert_called_once()
		self.assertIn("Do not resend", result["message"])
		self.assertEqual(self.request(f"/questions/{result['question_id']}")["messages"][0]["text"], "Once only")
		after = ledger.read_bytes().splitlines()
		self.assertEqual(after[:-1], before)

	def test_bookmark_on_creation(self):
		"""A new question is bookmarked in the same ledger write only when asked, and the flag persists."""
		ledger = Path(F.ENV["MASTER_LEDGER_FILE"])
		before = len(ledger.read_bytes().splitlines())
		plain = self.request("/questions", {"text": "Plain"}, 201, "POST")["question_id"]
		off = self.request("/questions", {"text": "Off", "bookmarked": False}, 201, "POST")["question_id"]
		marked = self.request("/questions", {"text": "Marked", "bookmarked": True}, 201, "POST")["question_id"]
		self.assertEqual(len(ledger.read_bytes().splitlines()) - before, 3)
		self.assertEqual([self.request(f"/questions/{n}")["bookmarked"] for n in (plain, off, marked)], [False, False, True])
		rows = {row["id"]: row for row in self.request("/questions")["other"]}
		self.assertEqual([rows[n]["bookmarked"] for n in (plain, off, marked)], [False, False, True])
		self.assertEqual(sum(row["title"] == "Marked" for row in rows.values()), 1)
		self.request(f"/questions/{marked}/bookmark", {"bookmarked": False})
		self.assertFalse(self.request(f"/questions/{marked}")["bookmarked"])
		self.request("/questions", {"text": "Bad", "bookmarked": "yes"}, 400, "POST")

	def test_bookmark_on_creation_survives_timeout(self):
		"""A lost response after publication still leaves the question bookmarked once."""
		run = subprocess.run
		def interrupted(args, **kwargs):
			"""Run the writer successfully, then simulate a timeout carrying its stderr receipt."""
			proc = run(args, **kwargs)
			raise subprocess.TimeoutExpired(args, kwargs["timeout"], stderr=proc.stderr.encode())
		with patch.object(subprocess, "run", side_effect=interrupted):
			n = self.request("/questions", {"text": "Lost reply", "bookmarked": True}, 201, "POST")["question_id"]
		self.assertTrue(self.request(f"/questions/{n}")["bookmarked"])

	def test_cli_and_hub(self):
		"""Marking a question read and unread works through the CLI and the API, and does not change the inbox."""
		n = self.ledger.chat_write("ask", text="Which route?", project="other")
		path = f"/questions/{n}"
		q = self.request(path)
		self.assertIsNone(q["read"])
		self.request(path + "/read", {"read": True, "revision": q["revision"]}, 409)

		self.ledger.chat_write("reply", n, "Use the main route.")
		before = self.request(path)
		self.assertEqual((before["turn"], before["read"]), ("answered", False))
		inbox = self.ledger.M.read_inbox()
		self.assertIn("marked as read", F.cli("q-read", f"Q{n}", check=True)[1])
		self.assertIn("Read status: Read", F.cli("q-show", n, check=True)[1])
		self.assertEqual(self.request(path), dict(before, read=True))
		rows = self.request("/panels?ids=questions&project=other")["panels"]["questions"]["data"]["other"]
		self.assertTrue(next(row for row in rows if row["id"] == n)["read"])
		self.assertIn("marked as unread", F.cli("q-read", n, "--undo", check=True)[1])
		self.assertEqual(self.request(path), before)
		self.assertEqual(self.ledger.M.read_inbox(), inbox)

	def test_rest_rejects_a_reply_racing_the_receipt(self):
		"""A read receipt with a stale revision, or sent while a new reply arrives, is rejected with a conflict."""
		n = self.ledger.chat_write("ask", text="First question")
		self.ledger.chat_write("reply", n, "First reply")
		path = f"/questions/{n}"
		before = self.request(path)
		receipt = {"read": True, "revision": before["revision"]}
		for bad in ({"read": True}, {"read": 1, "revision": 2}, {"read": True, "revision": True}):
			self.request(path + "/read", bad, 400)
		self.assertEqual(self.request(path + "/read", receipt), {"question_id": n, "read": True})
		self.request(path + "/followup", {"text": "One detail", "revision": before["revision"]}, method="POST")
		self.request(path + "/read", receipt, 409)
		waiting = self.request(path)
		self.assertTrue(waiting["read"])
		dashboard = self.client.api.D
		write = dashboard._question_write

		def with_new_reply(*args, **kwargs):
			"""Add a reply to the question, then perform the original write, so the write meets a changed revision."""
			self.ledger.chat_write("reply", n, "Second reply")
			return write(*args, **kwargs)

		with patch.object(dashboard, "_question_write", side_effect=with_new_reply):
			self.request(path + "/read", {"read": True, "revision": waiting["revision"]}, 409)
		current = self.request(path)
		self.assertEqual((current["turn"], current["read"]), ("answered", False))
		self.assertEqual(current["messages"][-1]["text"], "Second reply")
		self.ledger.item_reopen("q", n, text="Which day?")
		open_q = self.request(path)
		self.assertTrue(open_q["open"])
		self.assertFalse(open_q["read"])
		self.ledger.set_question_read(n, True, open_q["revision"])
		self.request(path + "/answer", {"answer": "Friday", "revision": open_q["revision"]}, method="POST")
		self.ledger.chat_write("reply", n, "Which time?", ask=True)
		self.assertEqual((self.request(path)["turn"], self.request(path)["read"]), ("author", False))

	def test_read_revision_survives_edit_and_archive(self):
		"""The read flag follows the question revision: an edit clears it, archiving keeps it."""
		n = self.ledger.q_add("Draft prompt", title="Review")
		path = f"/questions/{n}"
		q = self.request(path)
		self.ledger.set_question_read(n, True, q["revision"])
		self.ledger.chat_write("set", n, topic="Planning")
		self.assertTrue(self.request(path)["read"])
		self.ledger.q_edit(n, text="Revised prompt")
		q = self.request(path)
		self.assertFalse(q["read"])
		self.assertTrue(q["open"])
		self.ledger.set_question_read(n, True, q["revision"])
		self.assertEqual(self.ledger.ledger_events()[-1]["master_revision"], q["revision"])
		self.ledger.set_question_bookmark(n, True)
		self.ledger.q_answer(n, "Approved", track=False)
		archive = self.ledger.M._submod("archiver")._archive_ledger(None)
		self.assertGreaterEqual(archive["archived_items"], 1)
		archived = self.request(path)
		self.assertTrue(archived["read"])
		self.assertFalse(archived["open"])
		self.assertIn("Read status: Read", F.cli("q-show", n, check=True)[1])
		self.request(path + "/read", {"read": False, "revision": archived["revision"]})
		rows = self.request("/questions")["other"]
		self.assertFalse(next(row for row in rows if row["id"] == n)["read"])
		self.assertEqual(self.request(path), dict(archived, read=False))


if __name__ == "__main__":
	unittest.main()
