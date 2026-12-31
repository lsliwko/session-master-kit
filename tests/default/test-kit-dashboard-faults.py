#!/usr/bin/env python3
"""Dashboard figures and states after failures and changes: unread counts, live task figures, transcripts read in part, hook retries,
failed thread starts, a replaced ledger.
Usage: python3 -I test-kit-dashboard-faults.py [KIT_ROOT]"""
import io
import os
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv.pop(1)) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else tkit.ROOT
KIT = tkit.kit_dir(root=ROOT)
sys.path.insert(0, KIT)
import master  # noqa: E402,F401  (sets the kit up for its modules)
import providers as P  # noqa: E402
from smk.dashboard import backup_notice, command_apply, embedding_queue, hook_api, metrics_usage_rows, snapshot, server_v3, api_core  # noqa: E402


class Dashboard(unittest.TestCase):
	def test_handled_posts_are_not_unread_per_project(self):
		posts = [{"project_id": "a"}, {"project_id": "b", "handled": True}]
		view = snapshot.project_snapshot({"_inbox": (posts, 0), "master": {"inbox_unread": 1}}, "b", {"context"}, name="b")
		self.assertEqual(view["master"]["inbox_unread"], 0)

	def test_refreshed_figures_are_not_overwritten_by_the_old_live_part(self):
		memo = {"lock": threading.Lock(), "writes": 1, "snap": None, "at": 0, "live": None, "live_at": 0}
		live = {"tasks": 1, "_stats_sig": "old"}
		with patch.object(api_core, "_MEMO", memo), patch.object(api_core, "_check_ledger", lambda: None), \
				patch.object(api_core, "_memo", lambda name, at: live if name == "live" else None), patch.object(api_core.perf, "made_new", lambda: None), \
				patch.object(api_core.snapshot, "shared_snapshot", lambda *a: {"tasks": 2, "_live_sig": "new"}):
			self.assertEqual(api_core._snapshot()["tasks"], 2)

	def test_failed_block_is_read_again(self):
		ent = {"offset": 0}
		lines = metrics_usage_rows._new_lines(io.BytesIO(b"a\nb\n"), ent)
		next(lines)
		lines.close()
		self.assertEqual(ent["offset"], 0)

	def test_one_bad_message_does_not_drop_the_rest(self):
		claude = P.get_provider("claude")
		bad = b'{"type":"assistant","message":"usage","x":"usage"}'
		good = b'{"type":"assistant","message":{"id":"m","usage":{"input_tokens":1}}}'
		self.assertEqual([r[0] for r in claude.usage_rows("claude", [bad, good])], ["m"])

	def test_failed_first_hook_call_is_not_repeated_by_every_waiter(self):
		calls, errors, entered, release = [], [], threading.Event(), threading.Event()

		def fail(req):
			calls.append(1)
			entered.set()
			release.wait(25)
			raise RuntimeError("boom")

		def call():
			try:
				hook_api.run("h", b"", {}, "", "c", "rid-1")
			except Exception as ex:
				errors.append(ex)

		master_ = SimpleNamespace(PROJECT=KIT, STATE=KIT)
		with patch.object(hook_api, "shared", SimpleNamespace(M=master_)), patch.object(hook_api, "_forked", fail), \
				patch.object(hook_api, "_spawned", fail), patch.object(hook_api.hook_calls, "log", lambda *a: None):
			threads = [threading.Thread(target=call) for _ in range(3)]
			threads[0].start()
			entered.wait(25)
			first = hook_api._RESULTS[("rid-1", None)]
			waiting, real = threading.Semaphore(0), first.wait
			first.wait = lambda timeout=None: waiting.release() or real(timeout)
			for t in threads[1:]:
				t.start()
			for _ in threads[1:]:
				waiting.acquire(timeout=25)
			release.set()
			for t in threads:
				t.join(25)
		self.assertEqual((len(calls), len(errors)), (1, 3))

	def test_failed_thread_start_frees_the_backup_check(self):
		def no_thread(*a, **k):
			raise RuntimeError("no threads")

		with patch.object(backup_notice, "threading", SimpleNamespace(Thread=no_thread)), patch.object(backup_notice.backup_index, "folders", lambda: ["x"]), \
				patch.object(backup_notice, "_silenced", lambda: False), patch.object(backup_notice, "_last", {}):
			backup_notice.warning()
		self.assertTrue(backup_notice._busy.acquire(blocking=False))
		backup_notice._busy.release()

	def test_replaced_ledger_is_read_from_its_start(self):
		with tempfile.TemporaryDirectory() as tmp:
			path, other = os.path.join(tmp, "l"), os.path.join(tmp, "n")
			with open(path, "w") as f:
				f.write('{"put": ["Q1"]}\n')
			with patch.object(embedding_queue.shared, "ledger", SimpleNamespace(ledger_path=lambda: path)):
				cursor, _ = embedding_queue._changes(None)
				with open(other, "w") as f:
					f.write('{"put": ["Q2"]}\n{"put": ["Q3"]}\n')
				os.replace(other, path)
				self.assertEqual(embedding_queue._changes(cursor)[1], {2, 3})

	def test_a_first_look_at_an_unfinished_line_reads_it_later(self):
		with tempfile.TemporaryDirectory() as tmp:
			path = os.path.join(tmp, "l")
			long = '{"put": ["Q1"], "text": "%s"}\n' % ("x" * 200000)
			with patch.object(embedding_queue.shared, "ledger", SimpleNamespace(ledger_path=lambda: path)):
				for start in ("", '{"put": ["Q9"]}\n', '{"put": ["Q9"]}\n' + long):
					for part in ('{"put": ["Q2"', long.replace("Q1", "Q2")[:-9]):
						rest = ']}\n' if part.endswith('"Q2"') else long[-9:]
						with open(path, "w", newline="\n") as f:
							f.write(start + part)
						cursor, ids = embedding_queue._changes(None)
						self.assertEqual((cursor[0], ids), (len(start), set()))
						with open(path, "a", newline="\n") as f:
							f.write(rest)
						self.assertEqual(embedding_queue._changes(cursor)[1], {2})

	def test_a_new_start_has_its_own_readiness(self):
		old = server_v3._READY
		with tempfile.TemporaryDirectory() as tmp, patch.object(server_v3, "shared", SimpleNamespace(M=SimpleNamespace(STATE=tmp))), \
				patch.object(server_v3.server_client, "ensure_key", lambda s: None), patch.object(server_v3, "_holder", lambda: None), \
				patch.object(server_v3, "_write_record", lambda: None), patch.object(hook_api, "publish", lambda port: None), \
				patch.object(server_v3.threading, "Thread", lambda **k: SimpleNamespace(start=lambda: None)):
			old.set()
			server_v3.started(1, "id")
			self.assertFalse(server_v3._READY.is_set())


if __name__ == "__main__":
	unittest.main()
