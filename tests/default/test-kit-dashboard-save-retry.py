#!/usr/bin/env python3
"""A save of the dashboard page that fails for a passing reason is sent again, with one request id, and is written once.
Usage: python3 -I test-kit-dashboard-save-retry.py [KIT_ROOT]"""
import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1]))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)
import dashfix as F  # noqa: E402
from dash_request import Client  # noqa: E402
sys.path.pop(0)

APP = os.path.join(F.SRC, "session-master-kit", "assets", "v2", "app.js")
HARNESS = next(node.value.value for node in ast.parse(HERE.with_name("test-kit-project-names.py").read_text(encoding="utf-8")).body
               if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "PAGE_HARNESS")
# Virtual time: a wait of a save ends at once and is recorded. `plan` holds one outcome per request: a status, 'network',
# 'lost' (saved, the answer lost) or 'hang' (no answer until the request is aborted). The server side writes once per id.
SERVE = """
const waits = [], sent = [], saved = new Map();
let plan = [], counter = 0;
stub.crypto.getRandomValues = bytes => { bytes.fill(0); bytes[0] = ++counter; return bytes; };
stub.setTimeout = (fn, ms) => { if (ms === 60000) { if (plan[0] === 'hang') queueMicrotask(fn); return 0; } if (ms <= 3000) { waits.push(ms); queueMicrotask(fn); } return 0; };
stub.clearTimeout = () => {};
stub.AbortController = AbortController;
stub.fetch = async (url, init) => {
  const path = url.replace('/api/v2', ''), id = init.headers['X-SMK-Request-Id'];
  sent.push([init.method, path, id]);
  const next = plan.length ? plan.shift() : 200;
  if (next === 'network') throw new Error('offline');
  if (next === 'hang') return new Promise((_, reject) => init.signal.addEventListener('abort', () => reject(new Error('aborted'))));
  if (next === 'lost' || next === 200) saved.set(id || 'none', init.body);
  if (next === 'lost') throw new Error('connection reset');
  const ok = next === 200;
  return {ok, status: next, json: async () => ok ? {ok: true, data: {message: 'Saved'}} : {ok: false, error: {code: next === 503 ? 'busy' : 'error', message: 'writer busy ' + next}}};
};
const api = vm.runInContext('api', stub);
const call = async (method = 'POST', path = '/x', body = {a: 1}) => {
  try { return {data: await api(method, path, body)}; } catch (e) { return {error: e.message, status: e.status, code: e.code}; }
};
const view = () => {
  const p = page(META, {});
  p.$nextTick = () => {}; p.said = []; p.toast = (text, kind) => p.said.push([text, kind || 'success']); p.refresh = () => {};
  p.watchSaves();
  return p;
};
const tick = async () => { for (let i = 0; i < 60; i++) await new Promise(r => setImmediate(r)); };
const reset = next => { plan = next; waits.length = 0; sent.length = 0; saved.clear(); };
const ids = () => sent.map(row => row[2]);
(async () => {
"""


class Page(unittest.TestCase):
	"""The page's save function, run by node with virtual time."""

	def node(self, body):
		"""Run BODY in the page and return the object it printed; skip without node."""
		node = shutil.which("node")
		if not node:
			self.skipTest("node is not installed")
		with tempfile.TemporaryDirectory() as folder:
			script = Path(folder, "page.js")
			script.write_text(HARNESS + SERVE + body + "\n})();", encoding="utf-8")
			done = subprocess.run([node, str(script), APP], capture_output=True, text=True, timeout=300)
		self.assertEqual(done.returncode, 0, done.stderr)
		return json.loads(done.stdout)

	def test_busy_once_twice_three_times(self):
		"""At most two more tries, after 1 s and 3 s, all with the same id."""
		out = self.node("""
const out = [];
for (const n of [1, 2, 3]) {
  reset(Array(n).fill(503));
  const result = await call('POST', '/x', {n});
  out.push({waits: waits.slice(), sent: sent.length, ids: new Set(ids()).size, id: !!ids()[0], saved: saved.size, result});
}
print(out);
""")
		self.assertEqual([row["waits"] for row in out], [[1000], [1000, 3000], [1000, 3000]])
		self.assertEqual([(row["sent"], row["ids"], row["id"], row["saved"]) for row in out], [(2, 1, True, 1), (3, 1, True, 1), (3, 1, True, 0)])
		self.assertEqual(out[0]["result"], {"data": {"message": "Saved"}})
		self.assertEqual(out[2]["result"]["error"], "Saving failed after 3 tries: writer busy 503")

	def test_which_failures_are_tried_again(self):
		"""Network, time-out, 502, 503 and 504 are; refusals are not; reads and the timing log are sent once."""
		out = self.node("""
const out = {again: [], once: []};
for (const failure of ['network', 'hang', 502, 503, 504]) { reset([failure]); const r = await call(); out.again.push([failure, sent.length, !!r.data]); }
for (const failure of [400, 401, 403, 404, 409, 413, 422, 500]) { reset([failure]); const r = await call(); out.once.push([failure, sent.length, r.status, waits.length]); }
reset([503]); await call('GET', '/meta', undefined); out.read = sent.length;
reset([503]); await call('POST', '/perf', {}); out.perf = sent.length;
print(out);
""")
		self.assertEqual(out["again"], [[f, 2, True] for f in ("network", "hang", 502, 503, 504)])
		self.assertEqual(out["once"], [[f, 1, f, 0] for f in (400, 401, 403, 404, 409, 413, 422, 500)])
		self.assertEqual((out["read"], out["perf"]), (1, 1))

	def test_an_unconfirmed_save_is_not_sent_again(self):
		"""503 `unavailable` can follow a write: one try, no offer."""
		out = self.node("""
reset([503]);
stub.fetch = (f => async (url, init) => { const r = await f(url, init); r.json = async () => ({ok: false, error: {code: 'unavailable', message: 'not confirmed'}}); return r; })(stub.fetch);
const r = await call(); print({sent: sent.length, r});
""")
		self.assertEqual((out["sent"], out["r"]["code"]), (1, "unavailable"))

	def test_a_resend_says_its_age(self):
		"""The first try has no age; each later one, also after a dismissed failure, counts from the first."""
		out = self.node("""
let now = 1000; stub.performance = {now: () => now + 0.25}; vm.runInContext('Date', stub).now = () => 10000000 - now;	// a clock set back
const ages = [];
stub.fetch = (f => async (url, init) => { ages.push(init.headers['X-SMK-Request-Age'] || null); now += 5000; return f(url, init); })(stub.fetch);
reset([503, 503, 503]); await call(); await call();
print(ages);
""")
		self.assertEqual(out, [None, "5000", "10000", "15000"])

	def test_lost_answer_is_one_entry(self):
		"""The try after a lost answer carries the id of the first one."""
		out = self.node("reset(['lost']); const r = await call(); print({sent: sent.length, saved: saved.size, r});")
		self.assertEqual((out["sent"], out["saved"]), (2, 1))

	def test_ids_of_later_saves(self):
		"""The same save after a failure keeps its id; a saved, refused or changed one, or one after another save, gets a new id."""
		out = self.node("""
const seen = [];
const one = async (next, path, body) => { reset(next); await call('POST', path, body); seen.push(ids()[0]); };
await one([503, 503, 503], '/x', {t: 'a'});
await one([], '/x', {t: 'a'});		// 1 same
await one([], '/x', {t: 'a'});		// 2 new: saved before
await one([503, 503, 503], '/x', {t: 'a'});
await one([400], '/x', {t: 'a'});		// 4 same, refused
await one([], '/x', {t: 'a'});		// 5 new
await one([503, 503, 503], '/x', {t: 'a'});
await one([503, 503, 503], '/x', {t: 'b'});
await one([], '/x', {t: 'a'});		// 8 new: the text was changed in between
await one([503, 503, 503], '/on', {});
await one([], '/off', {});
await one([], '/on', {});		// 11 new: another save in between
await one([503, 503, 503], '/y', {});
await one([], '/view-settings', {});
await one([], '/y', {});		// 14 same: a background save says nothing about this one
print(seen);
""")
		same = lambda a, b: out[a] == out[b]
		self.assertEqual([same(0, 1), same(1, 2), same(3, 4), same(4, 5), same(6, 8), same(9, 11), same(12, 14)],
		                 [True, False, True, False, False, False, True])

	def test_try_again_keeps_the_text_and_the_id(self):
		"""The text stays in the field, the page says which try runs, and after the third failure it offers to try again."""
		out = self.node("""
const p = view(), m = {kind: 'addQuestion', answer: 'my text', project: '', topic: '', error: ''};
p.modal = m; let closed = 0; p.closeModal = () => closed++; p.setOpt = () => {};
const notes = [];
reset([503, 503, 503]);
const set = stub.setTimeout; stub.setTimeout = (fn, ms) => { if (ms <= 3000) notes.push(p.saveTry); return set(fn, ms); };
const run = p.sendQuestion();
await tick();
const asked = {text: p.saveFail && p.saveFail.text, answer: m.answer, busy: p.busy, closed, sent: sent.length};
plan = [503];
p.saveFail.answer(true);
await run;
print({notes: notes.filter(x => x !== undefined), asked, after: {closed, sent: sent.length, ids: new Set(ids()).size, saved: saved.size, fail: p.saveFail, note: p.saveTry, busy: p.busy}});
""")
		self.assertEqual(out["notes"][:2], ["Saving, try 2 of 3", "Saving, try 3 of 3"])
		self.assertEqual(out["asked"], {"text": "Saving failed after 3 tries: writer busy 503", "answer": "my text", "busy": False, "closed": 0, "sent": 3})
		self.assertEqual(out["after"], {"closed": 1, "sent": 5, "ids": 1, "saved": 1, "fail": None, "note": "", "busy": False})

	def test_dismiss_and_a_new_click_replace_the_offer(self):
		"""Dismiss reports the failure; a new save of the same kind ends the older offer."""
		out = self.node("""
const p = view();
reset([503, 503, 503]);
let run = p.act('POST', '/x', {}); await tick(); p.saveFail.answer(false);
const dismissed = [await run, p.said.map(row => row[0]), p.saveFail];
reset([503, 503, 503]);
run = p.act('POST', '/x', {}); await tick();
const second = p.act('POST', '/x', {});
print({dismissed, old: await run, second: await second, fail: p.saveFail, ids: new Set(ids()).size});
""")
		self.assertEqual(out["dismissed"], [None, ["Saving failed after 3 tries: writer busy 503"], None])
		self.assertEqual((out["old"], out["second"], out["fail"], out["ids"]), (None, {"message": "Saved"}, None, 1))

	def test_page_shows_the_note_and_the_offer(self):
		"""The page has the quiet note, the message with its two buttons and the text on the pressed button."""
		assets = Path(F.SRC, "session-master-kit", "assets", "v2")
		page = (assets / "index.html").read_text(encoding="utf-8")
		for part in ('x-text="saveTry"', 'x-text="saveFail?.text"', '@click="saveFail.answer(true)"', '@click="saveFail.answer(false)"'):
			self.assertIn(part, page)
		self.assertIn("button[data-saving]::after", (assets / "app.css").read_text(encoding="utf-8"))
		self.assertIn("this.watchSaves();", Path(APP).read_text(encoding="utf-8").split("async init() {", 1)[1][:600])


class Server(unittest.TestCase):
	"""The dispatcher writes a repeated request id once and says busy with 503."""

	@classmethod
	def setUpClass(cls):
		"""Build and claim the private fixture project."""
		F.build()
		os.environ.update(F.ENV)
		cls.client = Client(F.KIT)
		from smk.dashboard import actions_core, api_core, api_routes, receipts
		api_core.SNAPSHOT_MAX_AGE_S = float("inf")
		cls.receipts, cls.actions_core, cls.routes = receipts, actions_core, api_routes

	def call(self, method, path, body, rid, expected=200, age=None):
		"""One write with request id RID; return the data or the error."""
		headers = {"Content-Type": "application/json", "Origin": "http://127.0.0.1:8000", "X-SMK-Request-Id": rid}
		if age is not None:
			headers["X-SMK-Request-Age"] = str(age)
		status, _, raw = self.client.request(method, "/api/v2" + path, headers, json.dumps(body).encode())
		self.assertEqual(status, expected, (method, path, raw[:400]))
		reply = json.loads(raw)
		return reply["data" if reply["ok"] else "error"]

	def restart(self):
		"""Forget what the process holds, as a new server does."""
		pass	# the file is read at every call: a restart keeps nothing in memory

	def count(self, title, kind="T"):
		"""How often the ledger file holds an item with TITLE as a new one."""
		rows = [json.loads(line) for line in Path(F.ENV["MASTER_LEDGER_FILE"]).read_text(encoding="utf-8").splitlines() if line]
		return len({key.split("/")[0] for row in rows for key, put in row.get("put", {}).items()
		            if key[:1] == kind and isinstance(put, dict) and title in (put.get("title"), put.get("text"))})

	@contextmanager
	def ledger_held(self):
		"""Another writer holds the ledger lock; the dashboard's children give up soon."""
		from smk.base import platform_compat as PC
		with PC.state_files().locked(F.ENV["MASTER_LEDGER_FILE"], 5, ".flock"), patch.object(self.actions_core, "LOCK_WAIT", 0.2):
			yield

	def test_a_repeated_id_writes_once_also_after_a_restart(self):
		"""The answer of the first write is given again."""
		first = self.call("POST", "/tasks", {"title": "Once only"}, "a" * 32, 201)
		self.assertEqual(self.call("POST", "/tasks", {"title": "Once only"}, "a" * 32, 201), first)
		self.restart()
		self.assertEqual(self.call("POST", "/tasks", {"title": "Once only"}, "a" * 32, 201), first)
		self.assertEqual(self.count("Once only"), 1)

	def test_a_save_older_than_the_kept_answers_is_refused(self):
		"""A resend whose answer may have been dropped runs nothing, also after a restart; new saves go on."""
		self.call("POST", "/tasks", {"title": "Dropped answer"}, "drop" * 8, 201)
		with patch.object(self.receipts, "KEEP", 1):
			self.call("POST", "/tasks", {"title": "Newer"}, "newer" * 8, 201)
		self.restart()
		error = self.call("POST", "/tasks", {"title": "Dropped answer"}, "drop" * 8, 409, age=60000)
		self.assertEqual((error["code"], self.count("Dropped answer")), ("outcome_unknown", 1))
		self.call("POST", "/tasks", {"title": "Fresh one"}, "fresh" * 8, 201)
		self.call("POST", "/tasks", {"title": "Late resend"}, "late" * 8, 201, age=0)

	def test_a_damaged_record_file_refuses_older_saves(self):
		"""What the file held is unknown: a resend from before is refused."""
		self.restart()
		Path(self.receipts._path()).write_text("{damaged", encoding="utf-8")
		error = self.call("POST", "/tasks", {"title": "After damage"}, "harm" * 8, 409, age=60000)
		self.assertEqual((error["code"], self.count("After damage")), ("outcome_unknown", 0))

	def test_an_id_of_another_save_is_refused(self):
		"""An id never answers for a different request."""
		self.call("POST", "/tasks", {"title": "First body"}, "b" * 32, 201)
		self.assertEqual(self.call("POST", "/tasks", {"title": "Other body"}, "b" * 32, 409)["code"], "conflict")
		self.assertEqual(self.count("Other body"), 0)

	def test_a_server_that_ended_during_the_write_does_not_write_again(self):
		"""The id is recorded before the write; without a recorded answer the repeat says that the outcome is unknown."""
		with patch.object(self.receipts, "done", lambda *a: None):
			self.call("POST", "/tasks", {"title": "Ended in between"}, "c" * 32, 201)
		self.restart()
		self.assertEqual(self.call("POST", "/tasks", {"title": "Ended in between"}, "c" * 32, 409)["code"], "outcome_unknown")
		self.assertEqual(self.count("Ended in between"), 1)

	def test_a_fault_of_the_server_keeps_the_id(self):
		"""After an answer that does not say whether something was written, the id is not run again."""
		from smk.dashboard import actions_add
		with patch.object(actions_add, "_add_task", side_effect=RuntimeError("boom")):
			self.call("POST", "/tasks", {"title": "Faulty"}, "d" * 32, 500)
		self.assertEqual(self.call("POST", "/tasks", {"title": "Faulty"}, "d" * 32, 409)["code"], "outcome_unknown")

	def test_an_unknown_outcome_of_the_writer_keeps_the_id(self):
		"""503 other than busy may follow a write."""
		from smk.dashboard import actions_add, api_core
		with patch.object(actions_add, "_add_task", side_effect=api_core.ApiError(503, "unavailable", "Save outcome unknown.")):
			self.call("POST", "/tasks", {"title": "Unknown"}, "i" * 32, 503)
		self.assertEqual(self.call("POST", "/tasks", {"title": "Unknown"}, "i" * 32, 409)["code"], "outcome_unknown")

	def test_a_refusal_frees_the_id(self):
		"""A refused request wrote nothing."""
		self.call("POST", "/tasks", {"title": ""}, "e" * 32, 422)
		self.assertNotIn("e" * 32, self.receipts._rows())

	def test_a_busy_ledger_answers_busy_and_writes_nothing(self):
		"""A held ledger lock is 503 busy for a task and for a question, and the same id saves it afterwards."""
		for path, body, title, rid in (("/tasks", {"title": "Waited task"}, "Waited task", "f" * 32),
		                               ("/questions", {"text": "Waited question"}, "Waited question", "g" * 32)):
			with self.ledger_held():
				self.assertEqual(self.call("POST", path, body, rid, 503)["code"], "busy")
			self.assertEqual(self.count(title, path[1].upper()), 0)
			self.call("POST", path, body, rid, 201)
			self.call("POST", path, body, rid, 201)
			self.assertEqual(self.count(title, path[1].upper()), 1, title)

	def test_a_lock_time_out_in_the_server_is_busy(self):
		"""A time-out raised inside the server process has the same answer."""
		from smk.base import platform_compat as PC
		from smk.dashboard import actions_add
		with patch.object(actions_add, "_add_task", side_effect=PC.state_files().LockTimeout("x is locked")):
			self.assertEqual(self.call("POST", "/tasks", {"title": "In process"}, "h" * 32, 503)["code"], "busy")
		self.call("POST", "/tasks", {"title": "In process"}, "h" * 32, 201)

	def test_the_record_stays_small(self):
		"""Old and surplus answers are dropped, the newest stay."""
		with patch.object(self.receipts, "KEEP", 3):
			for n in range(6):
				self.receipts.begin("keep-%027d" % n, "m")
		self.restart()
		self.assertEqual(sorted(k for k in self.receipts._rows() if k.startswith("keep-")), ["keep-%027d" % n for n in (3, 4, 5)])
		later = self.receipts.time.time() + self.receipts.KEEP_SECONDS + 1
		with patch.object(self.receipts.time, "time", return_value=later):
			self.receipts.begin("late-" + "0" * 27, "m")
		self.assertEqual([k for k in self.receipts._rows() if k], ["late-" + "0" * 27])	# "" holds the time of the newest drop


if __name__ == "__main__":
	unittest.main(argv=sys.argv[:1])
