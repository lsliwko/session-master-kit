"""Dashboard routes with real fixture files and an in-memory HTTP handler."""
import contextlib
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
import dashfix as F
import kit as tkit
from dash_request import Client


class Routes(unittest.TestCase):
	"""No listener or background process. The fixture CLI and the dispatcher share a ledger."""

	@classmethod
	def setUpClass(cls):
		"""Build and claim the private fixture project."""
		F.build()
		os.environ.update(F.ENV)
		cls.client = Client(F.KIT)
		cls.client.api.SNAPSHOT_MAX_AGE_S = float("inf")

	def call(self, method, path, body=None, expected=200):
		"""Check the JSON envelope before returning the data or error."""
		headers = {"Content-Type": "application/json", "Origin": "http://127.0.0.1:8000"}
		status, _, raw = self.client.request(method, "/api/v2" + path, headers, json.dumps(body).encode() if body is not None else b"")
		self.assertEqual(status, expected, (path, raw[:300]))
		reply = json.loads(raw)
		self.assertEqual(reply["ok"], expected < 400)
		return reply["data" if reply["ok"] else "error"]

	def test_the_whole_answer_has_the_size_limit(self):
		"""Data under the limit, the envelope around it over it: refused."""
		from unittest import mock
		_, _, raw = self.client.request("GET", "/api/v2/questions", {}, b"")
		with mock.patch.object(sys.modules["smk.dashboard.api_core"], "MAX_JSON", len(raw) - 3):
			self.call("GET", "/questions", expected=503)

	def test_cli_write(self):
		"""A cached list, CLI block, and direct detail agree before the lifetime expires."""
		self.call("GET", "/questions")
		F.cli("t-block", "1", "--on", "Q1", check=True)
		detail = self.call("GET", "/questions/1")
		listed = next(q for q in self.call("GET", "/questions")["open"] if q["id"] == 1)
		self.assertEqual(detail["blocking_tasks"], [1])
		self.assertEqual(listed["blocking_tasks"], [1])
		self.call("POST", "/tasks/1/start", {}, 409)
		self.call("POST", "/questions/1/answer", {"answer": "a", "revision": detail["revision"], "prompt": detail.get("prompt"), "chosen": None})
		self.assertFalse(self.call("GET", "/questions/1")["open"])
		self.assertEqual(self.call("GET", "/tasks/1")["state"], "idle")

	def test_task_actions(self):
		"""Create, pause, resume, close and reopen a task through the dispatcher."""
		tid = self.call("POST", "/tasks", {"title": "New task"}, 201)["task_id"]
		path = "/tasks/%s" % tid
		self.call("POST", path + "/pause", {})
		self.assertEqual(self.call("GET", path)["state"], "paused")
		self.call("POST", path + "/resume", {})
		self.call("POST", path + "/close", {"outcome": "invalid"}, 400)
		self.call("POST", path + "/close", {"result": "finished"})
		self.call("POST", path + "/start", {}, 409)
		self.call("POST", path + "/reopen", {})
		self.assertTrue(self.call("GET", path)["open"])
		self.call("POST", "/tasks/999/start", {}, 404)

	def test_approve_close(self):
		"""Approve only a review task and commit exactly one done event through the ledger writer."""
		from smk.dashboard import api_core, task_tokens
		tid = self.call("POST", "/tasks", {"title": "Review work"}, 201)["task_id"]
		path = "/tasks/%s" % tid
		idle = self.call("GET", path)
		self.assertNotIn("approve-close", idle["actions"])
		self.call("POST", path + "/approve-close", {}, 409)
		review = dict(idle, state="review", progress_pct=100)
		self.addCleanup(api_core._invalidate)
		with patch.object(task_tokens, "_load_task_progress_db", return_value=({tid: review}, {})):
			api_core._invalidate()
			panel = self.call("GET", "/tasks")
			self.assertEqual((panel["in_review"], panel["ready_to_merge"]), (1, 1))	# the legacy key keeps its value
			self.assertIn("approve-close", next(t for t in panel["open"] if t["id"] == tid)["actions"])
			self.assertIn("approve-close", self.call("GET", path)["actions"])
			self.call("POST", path + "/approve-close", {"outcome": "failed"}, 400)
			self.call("POST", path + "/approve-close", {})
			self.assertFalse(self.call("GET", path)["open"])
			self.assertEqual(self.call("GET", "/tasks")["in_review"], 0)
			self.call("POST", path + "/approve-close", {}, 409)
		events = lf.facts(F.ENV["MASTER_LEDGER_FILE"])
		done = [e for e in events if e.get("kind") == "t" and e.get("id") == tid and e.get("event") == "done"]
		self.assertEqual([(e["outcome"], e["text"]) for e in done], [("done", "Approved from dashboard")])

	def test_preferences_and_guards(self):
		"""Settings, conditional reads and validation use the same handler as the dashboard."""
		self.call("PATCH", "/view-settings", {"theme": "dark"})
		self.call("PATCH", "/view-settings", {"layout": {"order": ["tasks"]}})
		self.assertEqual(self.call("GET", "/view-settings")["theme"], "dark")
		self.call("PATCH", "/settings", {"unknown": True}, 400)
		self.call("PATCH", "/view-settings", {"theme": "x" * 20000}, 413)
		self.call("PUT", "/providers/claude/quota", {"remaining_pct": 50})
		self.call("DELETE", "/providers/claude/quota")
		self.call("GET", "/inbox?limit=0", expected=400)
		self.call("GET", "/inbox?limit=5")
		self.call("GET", "/panels?ids=tasks,questions")
		status, headers, _ = self.client.request("GET", "/api/v2/meta")
		self.assertEqual(status, 200)
		self.assertEqual(self.client.request("GET", "/api/v2/meta", {"If-None-Match": headers["ETag"]})[0], 304)
		self.assertEqual(self.client.request("POST", "/api/v2/tasks", {"Origin": "http://other.invalid"})[0], 403)

	def test_search_setup_inbox(self):
		"""Only the local dashboard can request setup. Verify delivery, errors and stale state."""
		from smk.dashboard import api_core, settings as dashboard_settings, shared
		path = "/sqlite/ask-master"
		body = {"server_id": self.call("GET", "/meta")["server_id"]}
		before = self.call("GET", "/inbox")["total"]
		self.call("POST", path, {}, 409)
		self.assertEqual(self.client.request("POST", "/api/v2" + path, {"Content-Type": "application/json"}, json.dumps(body).encode())[0], 403)
		settings = {"enabled_providers": ["ollama"]}
		with patch.object(api_core, "_snapshot", side_effect=AssertionError("usage snapshot")), \
		     patch.object(dashboard_settings, "_read_general_settings", return_value=settings):
			self.call("POST", path, body, 409)  # configured but not yet verified
			settings["providers_catalog"] = [{"id": "ollama", "model_discovery": "empty"}]
			with patch.object(shared.M, "post", side_effect=OSError):
				self.call("POST", path, body, 503)
			with patch.object(shared.M, "post", return_value=1) as post:
				for flags, sources in ((dict(semantic_docs=True), "Questions and docs"), (dict(semantic_docs=True, semantic_questions=False), "docs")):
					dashboard_settings._read_general_settings.return_value = {**settings, **flags}
					self.call("POST", path, body, 201)
					self.assertIn(f"set up semantic search for {sources}. ", post.call_args.args[1])
			dashboard_settings._read_general_settings.return_value = settings
			result = self.call("POST", path, body, 201)
		inbox = self.call("GET", "/inbox")
		self.assertEqual(inbox["total"], before + 1)
		msg = inbox["items"][0]
		self.assertEqual(msg["id"], result["inbox_post"])
		self.assertEqual(msg["from"], "dashboard")
		self.assertTrue(msg["unread"])
		self.assertIn("set up semantic search for Questions. Install qwen3-embedding:4b-q8_0", msg["text"])
		self.assertIn("start local Ollama", msg["text"])

	def test_project_view_settings(self):
		"""All project controls can persist distinct digests and can reset to All together."""
		route = "/view-settings"
		panels = self.client.api._PROJECT_PANELS
		self.assertEqual(len(panels), 6)
		opts = {p: {"project": {"sha256": "%064x" % n}} for n, p in enumerate(sorted(panels))}
		self.call("PATCH", route, {"layout": {"opts": opts}})
		self.assertEqual(self.call("GET", route)["layout"]["opts"], opts)
		opts = {p: {"project": ""} for p in panels}
		reply = self.call("PATCH", route, {"layout": {"opts": dict(opts, notes={"project": ""}, providers={"project": ""})}})
		self.assertCountEqual(reply["dropped"], ["/layout/opts/notes/project", "/layout/opts/providers/project"])
		self.assertEqual(self.call("GET", route)["layout"]["opts"], opts)

	def test_project_controls(self):
		"""Keep the global selector, dynamic chart template and validator in agreement."""
		assets = Path(__file__).resolve().parents[2] / "session-master-kit" / "assets" / "v2"
		js = (assets / "app.js").read_text(encoding="utf-8")
		html = (assets / "index.html").read_text(encoding="utf-8")
		ids = js.split("const PROJECT_PANELS = [", 1)[1].split("];", 1)[0].replace("'", "").split(", ")
		self.assertCountEqual(ids, self.client.api._PROJECT_PANELS)
		self.assertIn("setGlobalProject($event.target.value)", html)
		self.assertIn("syncProjectSelect($el, p.id)", html)
		for panel in set(ids) - {"usage-recent"}:
			self.assertIn("syncProjectSelect($el, '%s')" % panel, html)

	def test_view_settings_keep_valid_siblings(self):
		"""One PATCH keeps valid entries, reports original paths and stores only the clean view."""
		route = "/view-settings"
		self.call("PATCH", route, {"theme": "light", "layout": {"refresh": 30}})
		reply = self.call("PATCH", route, {"theme": "invalid-theme", "extra/key~": "rejected-value", "layout": {
			"order": ["tasks", "old-panel", "tasks", {}, "notes"],
			"hidden": [],
			"refresh": 5.5,
			"obsolete": True,
			"opts": {
				"tasks": {"group": "question", "recentLimit": 0, "showRecent": False, "wide": False,
				          "project": {"sha256": "invalid-digest"}, "key/~": "rejected-value"},
				"notes": None,
				"retired": {"wide": True},
			},
		}})
		saved = {"theme": "light", "layout": {"order": ["tasks", "notes"], "hidden": [],
				 "opts": {"tasks": {"group": "question", "recentLimit": 0, "showRecent": False, "wide": False}}}}
		self.assertCountEqual(reply.pop("dropped"), [
			"/theme", "/extra~1key~0", "/layout/order/1", "/layout/order/2", "/layout/order/3",
			"/layout/refresh", "/layout/obsolete", "/layout/opts/tasks/project",
			"/layout/opts/tasks/key~1~0", "/layout/opts/notes", "/layout/opts/retired",
		])
		self.assertEqual(reply, saved)
		self.assertEqual(self.call("GET", route), saved)
		self.assertEqual(json.loads(Path(self.client.api._view_path()).read_text()), dict(saved, schema=1))

	def test_view_settings_reject_empty_and_invalid_only_patches(self):
		"""Rejected-only writes preserve the file, and a non-object body is a bad request."""
		route = "/view-settings"
		layout = {"hidden": ["notes"], "refresh": 0}
		self.call("PATCH", route, {"theme": "dark", "layout": layout})
		path = Path(self.client.api._view_path())
		before = path.read_bytes()
		for body in ([], False, {}, "text"):
			with self.subTest(body=body):
				self.assertEqual(self.call("PATCH", route, body, 400)["code"], "bad_request")
		error = self.call("PATCH", route, {"layout": {"order": [1], "opts": {"tasks": {"wide": 1}},
		                                             "refresh": True}}, 400)
		self.assertCountEqual(error["dropped"], ["/layout/order/0", "/layout/opts/tasks/wide", "/layout/refresh"])
		self.assertEqual(path.read_bytes(), before)
		self.assertEqual(self.call("PATCH", route, {"theme": "light", "layout": {"hidden": ["old"]}}),
		                 {"theme": "light", "layout": layout, "dropped": ["/layout/hidden/0"]})
		self.assertEqual(self.call("PATCH", route, {"layout": {}}), {"theme": "light", "layout": {}, "dropped": []})

	def test_view_settings_read_and_merge_legacy_data(self):
		"""Keep valid stored fields when an older layout contains invalid entries."""
		route = "/view-settings"
		path = Path(self.client.api._view_path())
		self.call("PATCH", route, {"layout": {}})
		path.write_text(json.dumps({"theme": "dark", "layout": {"hidden": ["notes", "notes", "retired"], "refresh": -1}}))
		layout = {"hidden": ["notes"]}
		self.assertEqual(self.call("GET", route), {"theme": "dark", "layout": layout})
		self.assertEqual(self.call("PATCH", route, {"theme": "light", "layout": None}),
		                 {"theme": "light", "layout": layout, "dropped": ["/layout"]})

	def test_page_and_settings(self):
		"""Cover redirects, title, static assets and preference validation without a listener."""
		get = self.client.request
		self.assertEqual(get("GET", "/")[0], 302)
		status, _, body = get("GET", "/v2/dashboard")
		self.assertEqual(status, 200)
		self.assertIn(os.path.basename(F.PROJ).encode(), body.split(b"</title>")[0])
		self.assertEqual(get("GET", "/v2/assets/missing.js")[0], 404)
		self.assertEqual(get("GET", "/favicon.ico")[0], 200)
		self.assertEqual(get("GET", "/unknown")[0], 404)
		self.assertEqual(get("GET", "/api/server-id", {"Host": "other.invalid"})[0], 403)
		self.call("PATCH", "/settings", {"follow_master_only": True})
		self.call("PATCH", "/settings", {"enabled_providers": ["claude"], "delegation_instructions": "Read first."})
		self.call("PATCH", "/settings", {"provider_rules": []}, 422)
		self.assertEqual(self.call("GET", "/sqlite/databases/rag%2Fcode.sqlite")["query_count"], 4)
		self.call("GET", "/sqlite/databases/missing", expected=404)
		self.call("GET", "/tasks")

	def test_sqlite_independent_of_transcripts(self):
		"""Summary, refresh and database details stay available while token reporting is unavailable."""
		from smk.dashboard import api_core, shared
		with patch.object(api_core, "_snapshot", side_effect=AssertionError("usage snapshot")), \
		     patch.object(shared.M, "PROJECTS", Mock(rows={"home": {}, "other": {}}, index=lambda k: os.path.join(F.STATE, "rag", k))):
			with patch("smk.dashboard.metrics_sqlite._collect_sqlite_stats", return_value={"dbs": [{"name": "example", "tables": []}]}) as collect:
				row = self.call("GET", "/panels/sqlite?project=other")
				collect.assert_called_once_with(project_id="other")
				self.assertNotIn("tables", row["dbs"][0])
				self.assertNotIn("docs_benchmark", row)
				refresh = self.call("GET", "/panels?ids=sqlite&project=other")
				self.assertTrue(refresh["generated_at"])
				self.assertEqual(refresh["panels"]["sqlite"]["data"], row)
				self.assertEqual(self.call("GET", "/sqlite/databases/example?project=home")["tables"], [])
				collect.assert_called_with(project_id="home")
				self.call("GET", "/panels?ids=sqlite&project=missing", expected=400)
				self.call("GET", "/sqlite/databases/example?project=missing", expected=400)

	def test_run_consolidation_check(self):
		"""A manual check shares seen IDs with the daily worker and leaves its schedule intact."""
		from smk.dashboard import api_routes, shared
		from smk.search import doc_consolidate
		route = "/sqlite/consolidations/run"
		body = {"server_id": self.call("GET", "/meta")["server_id"]}
		path = Path(F.STATE, "doc-consolidate.json")
		state = {"date": "2026-01-01", "status": "ok", "seen": ["old"]}
		report = dict(status="ok", embedded=3, sections=5, suggestions=[
			dict(id="old", text="already sent"), dict(id="new", text="new overlap")])
		with F.changed_files({str(path): json.dumps(state)}), patch.object(doc_consolidate, "scan") as scan:
			self.call("GET", "/panels/sqlite")
			self.call("POST", route, {}, 409)
			self.call("POST", route, dict(body, project="other"), 400)
			self.assertEqual(self.client.request("POST", "/api/v2" + route, {"Content-Type": "application/json"}, json.dumps(body).encode())[0], 403)
			with api_routes._INDEX_LOCK:
				self.assertEqual(self.call("POST", route, body, 409)["code"], "busy")
			scan.assert_not_called()
			scan.return_value = {"status": "unavailable", "reason": "Cache unavailable."}
			self.assertEqual(self.call("POST", route, body, 503)["message"], "Cache unavailable.")
			scan.assert_called_once_with(shared.M.PROJECT, shared.M.CONFIG, shared.M.STATE)
			scan.side_effect = lambda *args: dict(report)
			with patch.object(shared.M, "post", return_value=None):
				self.call("POST", route, body, 503)
			self.assertEqual(json.loads(path.read_text()), state)
			before = self.call("GET", "/inbox")["total"]
			first = self.call("POST", route, body)
			self.assertEqual((first["status"], first["sent"]), ("partial", 1))
			self.assertIn("3 of 5", first["message"])
			again = self.call("POST", route, body)
			self.assertEqual(again["sent"], 0)
			self.assertIn("No new", again["message"])
			self.assertEqual(json.loads(path.read_text()), dict(state, seen=["new", "old"]))
			inbox = self.call("GET", "/inbox")
			self.assertEqual(inbox["total"], before + 1)
			self.assertIn("new overlap", inbox["items"][0]["text"])
			self.assertNotIn("already sent", inbox["items"][0]["text"])

	def test_sqlite_consolidations(self):
		"""Only explicit successful completions appear, including archived tasks in the selected project."""
		from smk.dashboard import api_core, shared
		path = Path(F.TMP, "consolidations.jsonl")
		route = "/sqlite/consolidations"
		info = dict(kept="docs/main.md", sources=["docs/one.md", "docs/two.md"], master="reviewer")
		done = dict(kind="t", event="done", ts="2026-01-01T10:00:00+00:00", text="Kept all examples.", doc_consolidation=info)
		with patch.dict(os.environ, MASTER_LEDGER_FILE=str(path)), \
		     patch.object(shared.M, "PROJECTS", Mock(rows={"home": {}, "other": {}})), \
		     patch.object(api_core, "_snapshot", side_effect=AssertionError("usage snapshot")), \
		     patch("smk.dashboard.metrics_sqlite._collect_sqlite_stats", side_effect=AssertionError("database scan")):
			self.assertEqual(self.call("GET", route), {"entries": []})
			lf.append(path, dict(kind="t", event="add", id=1), dict(done, id=1),
			          dict(kind="t", event="add", id=2, project_id="other"),
			          dict(done, id=2, outcome="done", ts="2026-01-02T10:00:00+00:00"),
			          dict(done, id=3, outcome="failed"), dict(done, id=4, event="status"),
			          dict(done, id=5, doc_consolidation={"kept": "docs/main.md"}),
			          dict(kind="t", id=6, event="done", text="Consolidated docs/main.md"))
			lf.put(path, {"archive/T1": True}, "archive")
			home = dict(info, task=1, ts=done["ts"], result=done["text"], project_id="home")
			other = dict(home, task=2, ts="2026-01-02T10:00:00+00:00", project_id="other")
			self.assertEqual(self.call("GET", route)["entries"], [other, home])
			self.assertEqual(self.call("GET", route + "?project=home")["entries"], [home])
			self.assertEqual(self.call("GET", route + "?project=other")["entries"], [other])
			self.call("GET", route + "?project=unknown", expected=400)
			path.write_bytes(b"invalid revision\n")
			self.call("GET", route, expected=503)

	def test_sqlite_scan_pending(self):
		"""An unfinished directory walk still exposes root files and is shared across state writes."""
		from smk.dashboard import metrics_sqlite as sql
		root = Path(F.STATE, "added.sqlite")
		nested = Path(F.STATE, "extra", "nested.sqlite")
		nested.parent.mkdir(exist_ok=True)
		def database(path):
			with contextlib.closing(sqlite3.connect(path)) as con:
				con.execute("create table x(y)")

		database(nested)
		self.addCleanup(nested.unlink)
		other = nested.with_name("other.sqlite")
		other.write_bytes(b"SQLite format 2\0")
		self.addCleanup(other.unlink)
		self.assertFalse(sql._is_database(str(other)), "another header is no database")
		self.addCleanup(root.unlink, missing_ok=True)
		with patch.object(sql, "_DISCOVER_ASYNC", True), patch.object(sql, "_DISCOVER_CACHE", {}), \
		     patch.object(sql, "_DISCOVER_RUNNING", {}), patch.object(sql.threading, "Thread") as thread:
			first = sql._discover_sqlite_dbs()
			self.assertTrue(first.pending)
			database(root)
			second = sql._discover_sqlite_dbs()
			self.assertIn(str(root), dict(second).values())
			thread.assert_called_once()
			worker = thread.call_args.kwargs
			worker["target"](*worker["args"])
			root.unlink()
			complete = sql._discover_sqlite_dbs()
			self.assertFalse(complete.pending)
			self.assertIn(str(nested), dict(complete).values())
			self.assertNotIn(str(root), dict(complete).values())
			thread.assert_called_once()

	def test_agent_launch_modes(self):
		"""Launch preferences stay local, merge per provider and reload identically in briefs and settings."""
		from smk.dashboard import settings, shared
		from smk.providers.models import agent_launch_modes
		key = "agent_launch_modes"
		path = Path(F.STATE, "general-settings.json")
		with F.changed_files({path: None}):
			initial = settings._read_general_settings()[key]
			both = lambda short, long=None: {"short": short, "long": long or short}
			self.assertEqual(initial, {pid: {"gpt": both("native_fresh", "process"), "claude": both("process"), "copilot": both("process")}.get(pid, both("auto")) for pid in shared.P.PROVIDERS})
			panel = self.call("GET", "/panels/providers")
			self.assertEqual(panel["settings"][key], initial)
			native = {"gpt": ["native_fresh", "native_inherited"], "claude": ["native_fresh"]}
			self.assertEqual({pc["id"]: pc["native_agent_modes"] for pc in panel["providers"]},
			                 {pid: native.get(pid, []) for pid in initial})
			self.assertFalse(path.exists())
			tiers = {"gpt": {"mid": "example-model"}, "claude": {"mid": "sonnet, high"}}
			path.write_text(json.dumps({"model_tiers": tiers}), encoding="utf-8")
			with patch.dict(shared.M.CONFIG, general_settings={key: {"gemini": "process"}}):
				self.call("PATCH", "/settings", {key: {"gpt": "native_inherited"}})
				result = self.call("PATCH", "/settings", {key: {"claude": "native_fresh"}})
				self.assertEqual(result[key], dict(initial, gpt=both("native_inherited"), claude=both("native_fresh"), gemini=both("process")))
				self.assertEqual(self.call("GET", "/panels/providers")["settings"][key], result[key])
				saved = shared.P.saved_settings(F.STATE, shared.M.CONFIG)
				self.assertEqual({pid: agent_launch_modes(pid, saved) for pid in initial}, result[key])
				other = shared.P.saved_settings(Path(F.TMP, "other-project"), {})
				self.assertEqual({pid: agent_launch_modes(pid, other) for pid in initial}, initial)
				before = path.read_bytes()
				self.assertEqual(json.loads(before)["model_tiers"], tiers)
				self.assertEqual(json.loads(before)[key], {"gpt": "native_inherited", "claude": "native_fresh"})
				for bad in (None, [], {"missing": "process"}, {"gpt": "process", "claude": "bad"}, {"claude": None}, {"claude": {}}, {"claude": {"medium": "auto"}}, {"claude": {"short": "bad"}}):
					self.call("PATCH", "/settings", {key: bad}, 422)
				self.assertEqual(path.read_bytes(), before)
				self.assertEqual(self.call("PATCH", "/settings", {key: {"claude": "auto"}})[key]["claude"], both("auto"))
				self.assertEqual(self.call("PATCH", "/settings", {key: {"claude": {"short": "process"}}})[key]["claude"], both("process", "auto"))
				self.assertEqual(self.call("PATCH", "/settings", {key: {"claude": {"long": "native_fresh"}}})[key]["claude"], both("process", "native_fresh"))
				self.assertEqual(self.call("PATCH", "/settings", {key: {"gemini": {"short": "auto"}}})[key]["gemini"], both("auto", "process"))
			kept = path.read_bytes()
			path.write_text("{}", encoding="utf-8")
			with patch.dict(shared.M.CONFIG, general_settings={key: "process"}):	# hand-edited: no object
				self.assertEqual(self.call("PATCH", "/settings", {key: {"gpt": {"short": "auto"}}})[key]["gpt"], both("auto", "process"))
			path.write_bytes(kept)

	def test_ollama_question_embedding_setting(self):
		"""Selecting or clearing a model preserves provider choices and overrides the project default."""
		from smk.dashboard import settings as dashboard_settings
		key = "ollama_embed_model"
		rows = self.call("GET", "/panels/providers")["providers"]
		self.assertEqual([(pc["id"], pc["embed_model_setting"]) for pc in rows if pc.get("embed_model_setting")], [("ollama", key)])
		path = Path(F.STATE) / "general-settings.json"
		settings = self.call("PATCH", "/settings", {"follow_master_only": True})
		self.assertEqual(settings[key], "qwen3-embedding:4b-q8_0")
		self.assertEqual(dashboard_settings._read_general_settings(search_only=True)[key], "qwen3-embedding:4b-q8_0")
		self.assertNotIn(key, json.loads(path.read_text(encoding="utf-8")))
		self.assertNotIn("ollama", settings["enabled_providers"])
		with patch.dict(self.client.api.D.M.CONFIG, general_settings={key: "from-project"}):
			self.assertEqual(self.call("PATCH", "/settings", {"follow_master_only": True})[key], "from-project")
			self.assertEqual(dashboard_settings._read_general_settings(search_only=True)[key], "from-project")
			saved = self.call("PATCH", "/settings", {key: "  all-minilm:latest  "})
			self.assertEqual(saved["enabled_providers"], settings["enabled_providers"])
			self.assertEqual(saved[key], "all-minilm:latest")
			for bad in (False, 1, [], "not a model", "x" * 121):
				self.call("PATCH", "/settings", {key: bad}, 422)
			self.call("PATCH", "/settings", {"delegation_instructions": "New"})
			self.assertEqual(json.loads(path.read_text(encoding="utf-8"))[key], saved[key])
			self.assertEqual(self.call("PATCH", "/settings", {key: ""})[key], "")
			self.assertEqual(dashboard_settings._read_general_settings(search_only=True)[key], "")
			self.assertEqual(self.call("PATCH", "/settings", {"follow_master_only": True})[key], "")

	def test_task_loop_panel_view_is_saved(self):
		"""The page's Task Loop panel keeps its place, visibility and height; it has no project filter."""
		layout = dict(order=["task-loop", "tasks"], hidden=["task-loop"], opts={"task-loop": {"height": "small", "wide": False}})
		self.assertEqual(self.call("PATCH", "/view-settings", {"layout": layout}).get("dropped", []), [])
		self.assertEqual(self.call("GET", "/view-settings")["layout"], layout)
		self.assertNotIn("task-loop", self.client.api._PROJECT_PANELS)

	def test_nudge_settings(self):
		"""Edit reminders in one transaction, keeping project-only triggers and unrelated settings."""
		from smk.upkeep import nudges
		path = Path(F.STATE, "general-settings.json")
		if path.exists():
			self.addCleanup(path.write_bytes, path.read_bytes())
		else:
			self.addCleanup(path.unlink, missing_ok=True)
		path.write_text('{"semantic_docs":false}', encoding="utf-8")
		route = "/task-loop/nudges"
		cfg = self.client.api.D.M.CONFIG
		schedules = [{"preset": "question-review"}, {"preset": "kit-enhancements", "priority": "high"},
		             {"id": "daily", "text": "News", "window": "09:00-12:30"}]
		loop = dict(recurring=schedules, stall_seconds=-1, completion_nudges=False, task_review_seconds="invalid",
		            nudges={"custom_project": dict(text="Read the report", seconds=7200)})
		with patch.dict(cfg, task_loop=loop, general_settings={}):
			rows = {r["id"]: r for r in self.call("GET", route)["rows"]}
			self.assertEqual(rows["task_review"]["source"], "plugin: task_progress")
			self.assertEqual(rows["ready"]["source"], "plugin: task_progress")
			self.assertEqual(rows["doc_consolidation"]["source"], "system")
			import importlib.util
			spec = importlib.util.spec_from_file_location("panel_task_progress", Path(__file__).resolve().parents[2] / "examples/plugins/task_progress.py")
			plugin = importlib.util.module_from_spec(spec)
			spec.loader.exec_module(plugin)
			from smk.dashboard import shared
			with patch.object(shared, "TP", None, create=True):
				self.assertNotIn("config", self.call("GET", route))
			with patch.object(shared, "TP", object(), create=True):	# an older plugin without the loop settings
				self.assertNotIn("config", self.call("GET", route))
			with patch.object(shared, "TP", plugin, create=True):
				defaults = self.call("GET", route)["config"]
				self.assertEqual(defaults, dict(interval_seconds=30, stop_gap_seconds=30, inbox_gap_seconds=120, stall_seconds=1200,
				                                keep_awake=True, require_quota=None))
				with patch.dict(cfg, task_loop=dict(loop, interval_seconds=45, require_quota=False, keep_awake=False)):
					changed = self.call("GET", route)["config"]
				self.assertEqual(changed, dict(defaults, interval_seconds=45, require_quota=False, keep_awake=False))
				self.assertEqual(self.call("GET", route)["rows"][0]["id"], "task_review")
				for wrong in (["no"], "no"):	# a task_loop entry that is no mapping reads as the defaults
					with patch.dict(cfg, task_loop=wrong):
						self.assertEqual(self.call("GET", route)["config"], defaults)
			self.assertEqual(rows["watchdog"]["source"], "system")
			self.assertEqual(rows["task:daily"]["source"], "user")
			self.assertEqual(rows["task:kit-enhancements"]["source"], "system")
			self.assertEqual(rows["task:question-review"]["source"], "system")
			self.assertEqual(rows["stalled"]["seconds"], 1200)
			self.assertEqual(rows.pop("task_review")["seconds"], 3600)
			self.assertFalse(rows["completion"]["enabled"])
			self.assertIsNone(rows["task:daily"]["seconds"])
			self.assertEqual({k: r["min_seconds"] for k, r in rows.items() if "min_seconds" in r},
			                 {"task:kit-enhancements": 300, "task:question-review": 300})
			self.assertEqual(rows["task:question-review"]["kind"], "special")
			rows["ready"].update(enabled=False, seconds=900)
			rows["custom_project"]["enabled"] = False
			rows["task:kit-enhancements"].update(text="Check pending fixes", seconds=7200)
			rows["task:daily"]["enabled"] = False
			rows["doc_consolidation"]["enabled"] = False
			custom = dict(id="custom_one", kind="reminder", enabled=True, text="Review changes", seconds=300)
			body = {"rows": list(rows.values()) + [custom]}
			saved = self.call("PATCH", route, body)
			self.assertEqual(saved, self.call("GET", route))
			result = {r["id"]: r for r in saved["rows"]}
			self.assertNotIn("task_review", result)
			self.assertEqual(result["custom_one"]["text"], custom["text"])
			self.assertEqual(result["custom_one"]["source"], "user")
			self.assertEqual(result["task:kit-enhancements"]["source"], "system")
			self.assertEqual(result["custom_project"], rows["custom_project"])
			self.assertFalse(result["ready"]["enabled"])
			self.assertEqual(result["ready"]["seconds"], 900)
			doc = json.loads(path.read_bytes())
			self.assertFalse(doc["semantic_docs"])
			self.assertNotIn("enabled_providers", doc)
			self.assertFalse(doc["suggest_doc_consolidations"])
			effective = nudges.effective_config(cfg, doc)["task_loop"]["recurring"]
			self.assertEqual(effective, [schedules[0], dict(schedules[1], every_hours=2, text="Check pending fixes"),
			                             dict(schedules[2], enabled=False)])
			before = path.read_bytes()
			for key, bad in [("ready", None), ("ready", {"kind": "reminder"}), ("stalled", {"text": "replace"}),
			                 ("ready", {"source": "user"}), ("custom_one", {"source": "plugin: fake"}),
			                 ("completion", {"enabled": 0}), ("doc_consolidation", {"seconds": 1}),
			                 ("task:daily", {"seconds": 3600}), ("task:kit-enhancements", {"seconds": 299}),
			                 ("task:kit-enhancements", {"seconds": 600.5}), ("task:kit-enhancements", {"min_seconds": 60}),
			                 ("task:kit-enhancements", {"title": "Other"}),
			                 ("task:question-review", {"seconds": 299}), ("custom_one", {"min_seconds": 1}),
			                 ("custom_one", {"seconds": True}), ("custom_one", {"seconds": 0}), ("custom_one", {"unit": 60}),
			                 ("task:question-review", None)]:
				test = dict(result)
				original = test.pop(key)
				if bad:
					test[key] = dict(original, **bad)
				error = self.call("PATCH", route, {"rows": list(test.values())}, 422)
				if bad and "min_seconds" in bad:
					self.assertIn("lowest interval", error["message"])
			self.call("PATCH", route, {"rows": saved["rows"] + [custom]}, 422)
			self.call("PATCH", route, {"rows": [], "unrelated": 0}, 400)
			self.assertEqual(path.read_bytes(), before)
			for seconds in (600, 300, 7200):
				result["task:kit-enhancements"]["seconds"] = seconds
				saved = self.call("PATCH", route, {"rows": list(result.values())})
				self.assertEqual(saved["rows"], list(result.values()))
				loaded, warnings = nudges.recurring_nudges.settings(nudges.effective_config(cfg, json.loads(path.read_bytes())))
				self.assertEqual(([round(e["every_hours"] * 3600) for e in loaded if "every_hours" in e], warnings), ([86400, seconds], []))
			for seconds, want in ((299, 86400), (300, 300)):	# an override in the project config follows the same limit
				project = {"task_loop": {"recurring": schedules, "nudges": {"task:kit-enhancements": {"seconds": seconds}}}}
				self.assertEqual([r["seconds"] for r in nudges.rows(project, {}) if r["id"] == "task:kit-enhancements"], [want])
			result["custom_one"]["seconds"] = 1	# reminders keep their limit of one second
			self.assertEqual(self.call("PATCH", route, {"rows": list(result.values())})["rows"], list(result.values()))
			lowest = {"task_loop": {"recurring": [{"id": "a", "text": "t", "every_hours": 0.0833}, {"id": "b", "text": "t"}]}}
			self.assertEqual({r["id"]: r["seconds"] for r in nudges.rows(lowest, {}) if "min_seconds" in r}, {"task:a": 300, "task:b": 86400})
			loaded, warnings = nudges.recurring_nudges.settings(nudges.effective_config(lowest, {"task_loop_nudges": {"task:b": {"seconds": 600}}}))
			self.assertEqual(([(e["id"], round(e["every_hours"] * 3600)) for e in loaded], warnings), ([("a", 300), ("b", 600)], []))
			without = [{k: v for k, v in r.items() if k != "min_seconds"} for r in result.values()]
			self.assertEqual(self.call("PATCH", route, {"rows": without})["rows"], list(result.values()))
			del result["custom_one"], result["task:daily"]
			after = self.call("PATCH", route, {"rows": list(result.values())})
			self.assertEqual(after["rows"], list(result.values()))
			self.assertEqual(nudges.effective_config(cfg, json.loads(path.read_bytes()))["task_loop"]["recurring"], effective[:2])
			self.call("PATCH", "/settings", {"suggest_doc_consolidations": True})
			restored = {r["id"]: r for r in self.call("GET", route)["rows"]}
			self.assertTrue(restored["doc_consolidation"]["enabled"])
			self.assertFalse(restored["ready"]["enabled"])

	def test_plugin_nudge_settings(self):
		"""Only enabled plugins expose timers. Saved intervals survive reloads, and source cannot be forged."""
		from smk.pluginhost import loader
		folder = Path(F.TMP, "interval-plugin")
		folder.mkdir(exist_ok=True)
		(folder / "sample.py").write_text(
			'def remind(payload): pass\ndef register(api): api.on("loop_tick", remind, interval_seconds=55)\n',
			encoding="utf-8")
		path = Path(F.STATE, "general-settings.json")
		if path.exists():
			self.addCleanup(path.write_bytes, path.read_bytes())
		else:
			self.addCleanup(path.unlink, missing_ok=True)
		route = "/task-loop/nudges"
		key = "plugin:sample:remind"
		plugins = {"dirs": [str(folder)]}
		with patch.dict(loader.home.CONFIG, plugins=plugins), patch.object(loader, "_PLUGINS", None), \
		     patch.object(loader, "PLUGIN_CMDS", {}):
			data = self.call("GET", route)
			timer = next(r for r in data["rows"] if r["id"] == key)
			self.assertEqual((timer["source"], timer["kind"], timer["seconds"]), ("plugin: sample", "special", 55))
			timer.update(enabled=False, seconds=120)
			self.assertEqual(self.call("PATCH", route, data)["rows"], data["rows"])
			self.assertEqual(json.loads(path.read_bytes())["task_loop_nudges"][key], {"enabled": False, "seconds": 120})
			self.call("PATCH", route, {"rows": [r for r in data["rows"] if r is not timer]}, 422)
			timer["source"] = "system"
			self.call("PATCH", route, {"rows": data["rows"]}, 422)
			plugins["disabled"] = ["sample"]
			loader.load_plugins(force=True)
			hidden = self.call("GET", route)
			self.assertNotIn(key, [r["id"] for r in hidden["rows"]])
			self.call("PATCH", route, hidden)
			plugins["disabled"] = []
			loader.load_plugins(force=True)
			timer["source"] = "plugin: sample"
			self.assertEqual(self.call("GET", route)["rows"], data["rows"])

	def test_consolidation_switch(self):
		"""Daily suggestions default on and persist independently of both search switches."""
		from smk.dashboard import embedding_queue, settings
		path = Path(F.STATE, "general-settings.json")
		if path.exists():
			self.addCleanup(path.write_bytes, path.read_bytes())
		else:
			self.addCleanup(path.unlink, missing_ok=True)
		key = "suggest_doc_consolidations"
		path.write_text("{}", encoding="utf-8")
		with patch.dict(self.client.api.D.M.CONFIG, general_settings={}), \
		     patch.object(embedding_queue, "settings_changed") as changed:
			self.assertTrue(self.call("GET", "/panels/sqlite")[key])
			for bad in (None, 1, "false", []):
				self.call("PATCH", "/settings", {key: bad}, 422)
			self.assertFalse(self.call("PATCH", "/settings", {key: False})[key])
			self.assertFalse(settings._read_general_settings(search_only=True)[key])
			panel = self.call("GET", "/panels/sqlite")
			self.assertEqual((panel[key], panel["semantic_docs"], panel["semantic_questions"]), (False, False, True))
			changed.assert_not_called()
			self.assertFalse(self.call("PATCH", "/settings", {"semantic_docs": True})[key])
			self.assertTrue(self.call("PATCH", "/settings", {key: True})[key])
			self.assertTrue(self.call("GET", "/panels/sqlite")["semantic_docs"])

	def test_semantic_switches(self):
		"""Separate project defaults and local switches survive saves and reject non-boolean input."""
		from smk.dashboard import embedding_queue, question_search, settings
		path = Path(F.STATE, "general-settings.json")
		if path.exists():
			self.addCleanup(path.write_bytes, path.read_bytes())
		else:
			self.addCleanup(path.unlink, missing_ok=True)
		path.write_text(json.dumps({"follow_master_only": False, "enabled_providers": ["ollama"]}), encoding="utf-8")
		for configured, docs in (({}, False), ({"semantic_docs": True}, True), ({"semantic_docs": False}, False)):
			with patch.dict(self.client.api.D.M.CONFIG, general_settings=configured):
				self.assertEqual(settings._read_general_settings(search_only=True)["semantic_docs"], docs)
				self.assertEqual(question_search.embedding_plan()[1:], (True, docs))
		with patch.dict(self.client.api.D.M.CONFIG, general_settings={}), \
		     patch.object(embedding_queue, "settings_changed") as changed:
			self.call("PATCH", "/settings", {"semantic_docs": False})
			changed.assert_not_called()
			self.call("PATCH", "/settings", {"semantic_docs": True})
			changed.assert_called_once()
			self.assertEqual(question_search.embedding_plan()[1:], (True, True))
		path.write_text(json.dumps({"follow_master_only": False, "enabled_providers": ["ollama"]}), encoding="utf-8")
		with patch.dict(self.client.api.D.M.CONFIG, general_settings={"semantic_docs": False}), \
		     patch.object(embedding_queue, "settings_changed") as changed:
			for bad in (None, 1, "false", []):
				self.call("PATCH", "/settings", {"semantic_questions": bad}, 422)
			self.assertFalse(settings._read_general_settings(search_only=True)["semantic_docs"])
			self.call("PATCH", "/settings", {"semantic_questions": True})
			changed.assert_not_called()
			saved = self.call("PATCH", "/settings", {"semantic_docs": True, "semantic_questions": False})
			changed.assert_called_once()
			self.assertTrue(saved["semantic_docs"])
			self.assertFalse(saved["semantic_questions"])
			self.assertIsNone(question_search.configured())
			self.assertEqual(question_search.embedding_plan()[1:], (False, True))
			saved = self.call("PATCH", "/settings", {"semantic_docs": False})
			self.assertFalse(saved["semantic_questions"])
			self.assertIsNone(question_search.embedding_plan()[0])

	def test_model_refresh_on_saved_target_change(self):
		"""Only successful changes of the effective local target wake the existing worker."""
		from smk.dashboard import embedding_queue, question_search, settings
		key = "ollama_embed_model"
		path = Path(F.STATE, "general-settings.json")
		if path.exists():
			self.addCleanup(path.write_bytes, path.read_bytes())
		else:
			self.addCleanup(path.unlink, missing_ok=True)
		path.write_text(json.dumps({"follow_master_only": True}), encoding="utf-8")
		with patch.object(embedding_queue, "settings_changed") as changed, patch.object(settings, "_read_general_settings", return_value={}):
			self.call("PATCH", "/settings", {key: "other"})
			changed.assert_not_called()
			self.call("PATCH", "/settings", {"enabled_providers": ["ollama"]})
			changed.assert_called_once()
			changed.reset_mock()
			self.call("PATCH", "/settings", {key: " other "})
			self.call("PATCH", "/settings", {key: "bad model"}, 422)
			with patch.object(question_search.shared.P, "write_atomic", side_effect=OSError("disk full")):
				self.call("PATCH", "/settings", {key: "new"}, 422)
			changed.assert_not_called()
			self.assertEqual(question_search.configured()[2], "other")
			self.call("PATCH", "/settings", {key: "new"})
			changed.assert_called_once()
			self.assertEqual(question_search.configured()[2], "new")
			changed.reset_mock()
			self.call("PATCH", "/settings", {key: ""})
			changed.assert_called_once()
			self.assertIsNone(question_search.configured())

	def test_limits(self):
		"""Validate the whole plan before writing. No provider or native settings are changed."""
		ct = self.client.api.D.CT
		route = "/providers/claude/context-limits"
		doc = {"providers": {"claude": {"master": {"recommended": 240000}, "agent": {"skipped": "0 sub-agent session(s)"}}}}
		with patch.object(ct, "load_tuned", return_value=doc), patch.object(ct, "apply_role_limits", return_value=None) as apply, \
		     patch.object(ct, "mark_seen", return_value=["master"]) as seen:
			self.call("POST", "/providers/missing/context-limits", {}, 404)
			for limits in (None, {}, {"agent": "recommended"}, {"master": 200000, "research": "recommended"}):
				self.call("POST", route, {"limits": limits}, 422)
			apply.assert_not_called()
			self.call("POST", route + "-seen", {})
			seen.assert_called_once()
			self.call("POST", route, {"limits": {"master": "recommended", "research": "max"}})
			self.assertEqual(apply.call_args[0][3:5], ("claude", {"master": 240000, "research": "max"}))

	def test_comments_and_restart(self):
		"""The server id and master fence must match before a comment or restart can run."""
		api = self.client.api
		ctx = {"server_id": "current", "command": ["python", "-I", "dashboard.py"]}
		handler = Mock(headers={"Host": "localhost", "Origin": "http://localhost"})
		body = {"server_id": "current", "fence": 7, "text": "comment"}
		with patch("dashboard._master_env", return_value=({}, {"fence_token": 7})), \
		     patch.object(api.subprocess, "run") as run, patch.object(api.D.M, "install_pending", return_value=False):
			for bad in (dict(body, server_id="old"), dict(body, fence=5), dict(body, text="")):
				with self.assertRaises(api.ApiError):
					api.post_note_comment(ctx, bad, "MI-1", handler)
			run.assert_not_called()
			run.return_value.returncode = 0
			self.assertEqual(api.post_note_comment(ctx, body, "MI-1", handler)[0], 201)
			run.side_effect = OSError
			with self.assertRaises(api.ApiError):
				api.post_server_action(ctx, body, "restart", handler)
			run.side_effect = api.subprocess.TimeoutExpired(["fixture"], 59.99995787499938)
			with self.assertRaisesRegex(api.ApiError, r"timed out after 60\.00 s"):
				api.post_server_action(ctx, body, "restart", handler)
			self.assertNotIn("after", ctx)
			run.side_effect = None
			self.assertEqual(api.post_server_action(ctx, body, "restart", handler)[0], 202)
			self.assertEqual(run.call_args[0][0], ctx["command"] + ["--json", "--startup-check"])
			self.assertEqual(ctx["after"], "restart")

	def test_priority_and_block(self):
		"""Priority changes, start and question linking use the fixture ledger."""
		tid = self.call("POST", "/tasks", {"title": "Triage"}, 201)["task_id"]
		path = "/tasks/%s/" % tid
		self.assertEqual(self.call("POST", path + "prioritize", {})["importance"], "high")
		self.call("POST", path + "start", {})
		self.call("POST", path + "block-on-question", {}, 400)
		self.call("POST", path + "block-on-question", {"title": "Decision", "text": "Proceed?"})
		self.assertTrue(self.call("GET", path[:-1])["waits_for"])

	def test_restart_observations(self):
		"""A pending install resets version reads. A busy host preserves the pending version."""
		import dashboard as d
		ctx = dict(kit_version="old", version_stamp=(), command=[], restarting=threading.Event(), shutting_down=Mock())
		ctx["shutting_down"].is_set.return_value = False
		clock = [0]

		def advance(delay):
			"""Advance the fake clock until a busy version check and a successful retry."""
			clock[0] += delay
			return clock[0] > 150

		ctx["shutting_down"].wait.side_effect = advance
		server, attempted = Mock(), set()
		with patch.object(d, "time") as timer, patch.object(d, "_kit_signature", return_value=("kit",)), \
		     patch.object(d.M, "install_pending", side_effect=lambda: clock[0] == 60), \
		     patch.object(d.M, "kit_version", return_value="new"), patch.object(d, "_check_restart") as check, \
		     patch.object(d.M, "load_1min", side_effect=[16, 1]), patch.dict(d.M.CONFIG, tooling={"max_load": 12}), \
		     patch("sys.stderr", new_callable=io.StringIO) as log:
			timer.monotonic.side_effect = lambda: clock[0]
			d._watch_kit_files(server, ctx, attempted)
			self.assertEqual(clock[0], 150)
			self.assertEqual(log.getvalue().strip(), "Dashboard restart postponed (busy)")
			self.assertFalse(ctx.get("restart_error"))
			check.assert_called_once()
			server.shutdown.assert_called_once()
			self.assertEqual(attempted, {"new"})

	def test_restart_changed_files(self):
		"""Retry a local edit if load spikes during startup. Keep the server on a real timeout."""
		import dashboard as d
		ctx = dict(kit_version="old", version_stamp=(), command=["fixture"], restarting=threading.Event(), shutting_down=Mock())
		ctx["shutting_down"].is_set.return_value = False
		clock = [0]

		def advance(delay):
			"""Two busy ticks followed by an available host."""
			if clock[0] in (10, 15):
				self.assertEqual(ctx["restart_error"], "Dashboard restart postponed (busy)")
			clock[0] += delay
			return clock[0] > 25

		ctx["shutting_down"].wait.side_effect = advance
		server = Mock()
		timeout = d.subprocess.TimeoutExpired(["fixture"], 59.99995787499938)
		with patch.object(d, "time") as timer, patch.object(d, "_kit_signature", side_effect=lambda: (clock[0] > 0,)), \
		     patch.object(d, "_file_sig", return_value=()), patch.object(d.M, "install_pending", return_value=False), \
		     patch.object(d.M, "load_1min", side_effect=[16, 1, 16, None, None]), patch.dict(d.M.CONFIG, tooling={"max_load": 12}), \
		     patch.object(d.subprocess, "run", side_effect=timeout) as run, patch("sys.stderr", new_callable=io.StringIO) as log:
			timer.monotonic.side_effect = lambda: clock[0]
			d._watch_kit_files(server, ctx, set())
			self.assertEqual(run.call_count, 2)
			server.shutdown.assert_not_called()
			self.assertIn("failed: timed out after 60.00 s", ctx["restart_error"])
			self.assertEqual(log.getvalue().splitlines(), ["Dashboard restart postponed (busy)", ctx["restart_error"]])

	def test_restart_watch_stops_without_kit(self):
		"""A server whose kit folder was deleted (a removed test copy) stops instead of lingering; an install in progress does not count."""
		import dashboard  # noqa: F401  (makes the smk package importable)
		from smk.dashboard import restart
		with tempfile.TemporaryDirectory() as gone:
			for installing, stops in ((True, False), (False, True)):
				ctx = dict(kit_version="old", version_stamp=(), command=[], restarting=threading.Event(), shutting_down=threading.Event())
				clock, server = [0], Mock()

				def advance(delay, ctx=ctx):
					"""Two watcher ticks, then the end of the loop."""
					clock[0] += delay
					return ctx["shutting_down"].is_set() or clock[0] > 10

				with patch.object(ctx["shutting_down"], "wait", side_effect=advance), patch.object(restart.time, "monotonic", side_effect=lambda: clock[0]), \
				     patch.object(restart.shared, "KIT_DIR", gone), patch.object(restart.shared.M, "install_pending", return_value=installing), \
				     patch.object(restart, "_kit_signature", return_value=()), patch.object(restart.shared.M, "kit_version", return_value="old"), \
				     patch("sys.stderr", new_callable=io.StringIO) as log:
					restart._watch_kit_files(server, ctx, set())
				self.assertEqual(server.shutdown.called, stops, installing)
				self.assertEqual(ctx["shutting_down"].is_set(), stops)
				self.assertEqual("kit folder" in log.getvalue(), stops)

	def test_port_search(self):
		"""Try the remembered port first and skip occupied candidates without binding a socket."""
		import dashboard as d
		with patch.object(d, "_start_port", return_value=8000), \
		     patch.object(d, "_DashboardServer", side_effect=[OSError, OSError, "server"]) as bind:
			self.assertEqual(d._bind_server(None, None, remembered=8001), "server")
			self.assertEqual([c[0][0][1] for c in bind.call_args_list], [8001, 8000, 8002])

	def test_pending_requests(self):
		"""Register a request before dispatch. Drain outstanding requests and publish readiness once."""
		import dashboard as d
		with patch.object(d.ThreadingHTTPServer, "__init__", return_value=None):
			server = d._DashboardServer(None, None)
		request = Mock()
		with patch.object(d.ThreadingHTTPServer, "process_request") as start, \
		     patch.object(d.ThreadingHTTPServer, "process_request_thread"):
			start.side_effect = OSError
			with self.assertRaises(OSError):
				server.process_request(request, None)
			self.assertFalse(server._active)
			start.side_effect = None
			server.process_request(request, None)
			server.process_request_thread(request, None)
			server.drain(0)
			request.close.assert_not_called()
			server.process_request(request, None)
			request.shutdown.side_effect = OSError
			server.drain(0)
			request.close.assert_called_once()
		ready = Path(F.TMP) / "ready"
		server.ready = (str(ready), "next")
		server.service_actions()
		self.assertEqual(ready.read_text(), "next")
		self.assertIsNone(server.ready)

	def test_replacement_failure(self):
		"""A failed replacement rebinds the original port, and both listeners are closed and drained."""
		import dashboard as d
		first, second = Mock(server_port=8123), Mock(server_port=8123)
		second.serve_forever.side_effect = KeyboardInterrupt

		def watch(target, args=(), daemon=None, **_):
			"""Request one version restart without launching a watcher (the waiting-folder thread of API v3 is not started)."""
			if target.__name__ == "background":
				from smk.dashboard import embedding_queue
				with patch.object(embedding_queue, "running", contextlib.nullcontext), patch.object(threading.Event, "wait"):
					target()
			if not args:
				return Mock()
			server, ctx, attempted = args
			if server is first:
				ctx["restart_version"] = "next"
				ctx["restarting"].set()
			else:
				self.assertIn("failed", ctx["restart_error"])
			return Mock()

		with patch.object(d, "_bind_server", side_effect=[first, second]) as bind, \
		     patch.object(d.PC, "process_row", return_value={"pid": 52, "start": "birth"}), patch.object(os, "getpid", return_value=52), \
		     patch.object(d.PC, "start_replacement", side_effect=OSError("unavailable")) as replace, \
		     patch.object(d.PC, "exec_replace") as execute, patch.object(d.M, "install_pending", return_value=False), \
		     patch.dict(d.M.CONFIG, dashboard_auto_restart=True), patch.dict(os.environ, SESSION_MASTER_DASHBOARD_AUTO_RESTART="1"), \
		     patch.object(d.threading, "Thread", side_effect=watch):
			self.assertEqual(d.main(["--port", "8123"]), 0)
			self.assertEqual(replace.call_args[0][0][-4:-2], ["--port", "8123"])
			execute.assert_not_called()
			self.assertTrue(bind.call_args[1]["restoring"])
			for server in (first, second):
				server.drain.assert_called_once()
				server.server_close.assert_called_once()
			self.assertFalse((Path(tkit.kit_state(F.KIT)) / "dashboard-8123.pid").exists())

	def test_existing_server(self):
		"""A remembered port is only a hint. A live PID must also serve this project."""
		import dashboard as d
		with patch.object(d.PC, "pid_alive", return_value=True), \
		     patch.object(d.PC, "command_line_of", return_value="dashboard.py"), patch("urllib.request.OpenerDirector.open") as get:
			state = Path(tkit.kit_state(F.KIT))
			state.mkdir(parents=True, exist_ok=True)
			marker = state / "dashboard-8012.pid"
			marker.write_text("123")
			self.addCleanup(marker.unlink)
			response = get.return_value.__enter__.return_value
			response.read.return_value = b'{"data":{"project":"other","project_key":"other"}}'
			self.assertIsNone(d.running_dashboard())
			self.assertIn("other", d._port_holder(8012))
			response.read.return_value = json.dumps({"data": {"project_key": d.PC.folder_key(d.M.PROJECT)}}).encode()
			self.assertEqual(d.running_dashboard(), (8012, 123))
			with patch.object(d, "serve") as serve:
				self.assertEqual(d.main([]), 0)
				serve.assert_not_called()
			port = state / "dashboard-port"
			for value, expected in (("bad", None), ("65536", None), ("8012", 8012)):
				port.write_text(value)
				self.assertEqual(d._last_port(str(port)), expected)
			get.side_effect = OSError
			self.assertIsNone(d.running_dashboard())
			self.assertEqual(d._port_holder(8012), "")

	def test_kit_signature(self):
		"""Only installed Python files affect the restart check. Compile the observed source before startup."""
		import dashboard as d
		root = Path(F.TMP) / "watch"
		(root / ".state").mkdir(parents=True)
		source = root / "app.py"
		source.write_text("pass")
		(root / ".state" / "temp.py").write_text("ignored")
		with patch.object(d, "KIT_DIR", str(root)), patch.object(d.subprocess, "run") as run:
			files = d._kit_signature()
			self.assertEqual([p for p, _, _ in files], [str(source)])
			d._check_restart(["fixture"], files)
			self.assertEqual(run.call_args[0][0], ["fixture", "--json", "--startup-check"])
			source.write_text("def broken(:")
			with self.assertRaises(SyntaxError):
				d._check_restart(["fixture"], d._kit_signature())
			run.assert_called_once()

	def test_startup_check(self):
		"""Check the replacement API before binding a socket, even if snapshot collection would stall."""
		from smk.dashboard import server
		flags = ["--json", "--startup-check"]
		with patch.object(server.snapshot, "collect_snapshot", side_effect=AssertionError("collected panels")) as collect, \
		     patch.object(server, "_bind_server", side_effect=AssertionError("started listener")), \
		     patch.object(server.shared, "_load") as load:
			self.assertEqual(server.main(flags), 0)
			load.assert_called_once_with("dashboard_api_v2")
			load.return_value.bind.assert_called_once()
			load.side_effect = ImportError("bad API")
			with self.assertRaises(ImportError):
				server.main(flags)
			collect.assert_not_called()
			with self.assertRaisesRegex(AssertionError, "collected panels"):
				server.main(["--json"])

	def test_json_without_internal_keys(self):
		"""`--json` prints the snapshot without the keys which start with "_": they are for the server and may hold bytes."""
		from smk.dashboard import server
		found = {"context": {}, "_stats_rows": [{"raw": b"x"}], "_sources": [b"y"]}
		with patch.object(server.snapshot, "collect_snapshot", return_value=found), \
		     patch.object(server.shared, "_load"), patch("sys.stdout", new_callable=io.StringIO) as out:
			self.assertEqual(server.main(["--json"]), 0)
		self.assertEqual(json.loads(out.getvalue()), {"context": {}})

	def test_pending_asset_bytes(self):
		"""A CRLF asset is served byte for byte until the install is complete."""
		api = self.client.api
		asset = Path(F.TMP) / "fixture.js"
		original = b"one\r\ntwo\r\n"
		asset.write_bytes(original)
		with patch.dict(api._PAGE_FILES, {"app.js": str(asset)}), patch.object(api.D.M, "install_pending", return_value=False) as pending:
			version, files = api._page_assets()
			self.assertEqual(files["app.js"], original)
			pending.return_value = True
			asset.write_bytes(original + b"three")
			self.assertEqual(api._page_assets()[0], version)
			self.assertEqual(self.client.request("GET", "/v2/assets/app.js")[2], original)
			pending.return_value = False
			self.assertNotEqual(api._page_assets()[0], version)


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]])
