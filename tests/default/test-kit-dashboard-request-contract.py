"""Dashboard API request contract: route table against DASHBOARD-API.md, method errors and strict write bodies."""
import json
import os
import re
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dashfix as F
from dash_request import Client


class RequestContract(unittest.TestCase):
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
		self.assertEqual(status, expected, (method, path, raw[:300]))
		reply = json.loads(raw)
		self.assertEqual(reply["ok"], expected < 400)
		return reply["data" if reply["ok"] else "error"]

	def test_route_families_are_documented(self):
		"""Every first path segment of the route table appears in DASHBOARD-API.md as a path."""
		from smk.dashboard import api_routes
		with open(os.path.join(F.SRC, "DASHBOARD-API.md"), encoding="utf-8") as f:
			doc = f.read()
		families = {re.match(r"/([a-z-]+)", pattern).group(1) for _verb, pattern, _fn in api_routes.ROUTES}
		self.assertGreaterEqual(len(families), 15)
		for family in sorted(families):
			self.assertIn("/" + family, doc, "route family /%s is missing from DASHBOARD-API.md" % family)

	def test_wrong_method_lists_allowed_methods(self):
		"""A known path with another method is 405 with a sorted Allow header; an unknown path is 404."""
		from smk.dashboard import api_core, api_routes
		for method, route, allow in (("DELETE", "/tasks", "GET, POST"), ("POST", "/meta", "GET"), ("GET", "/tasks/1/start", "POST"),
		                             ("PUT", "/questions/1/bookmark", "PATCH"), ("POST", "/questions/1/pictures/1", "GET")):
			with self.assertRaises(api_core.ApiError) as raised:
				api_routes._match(method, route)
			self.assertEqual((raised.exception.status, raised.exception.code, raised.exception.headers), (405, "method_not_allowed", {"Allow": allow}), route)
		with self.assertRaises(api_core.ApiError) as raised:
			api_routes._match("GET", "/no-such-resource")
		self.assertEqual((raised.exception.status, raised.exception.code), (404, "not_found"))
		self.call("GET", "/no-such-resource", expected=404)

	def test_task_edit_requires_the_version(self):
		"""A PATCH without version cannot skip the stale-edit check; a stale version is a conflict and nothing changes."""
		tid = self.call("POST", "/tasks", {"title": "Edit contract"}, 201)["task_id"]
		path = "/tasks/%s" % tid
		self.call("PATCH", path, {"title": "Unversioned", "description": "d"}, 400)
		self.call("PATCH", path, {"title": "Stale", "description": "d", "version": "stale"}, 409)
		self.assertEqual(self.call("GET", path)["title"], "Edit contract")
		current = self.call("GET", path)["edit_version"]
		self.call("PATCH", path, {"title": "Versioned", "description": "d", "version": current})
		self.assertEqual(self.call("GET", path)["title"], "Versioned")

	def test_task_action_bodies_are_strict(self):
		"""Actions without parameters refuse a body; close takes only string outcome and result. Refusals leave the task unchanged."""
		tid = self.call("POST", "/tasks", {"title": "Body contract"}, 201)["task_id"]
		path = "/tasks/%s" % tid
		before = self.call("GET", path)
		for action in ("start", "pause", "resume", "prioritize", "reopen"):
			self.call("POST", path + "/" + action, {"unexpected": True}, 400)
		self.call("POST", path + "/close", {"extra": 1}, 400)
		self.call("POST", path + "/close", {"result": ["finished"]}, 400)
		self.call("POST", path + "/close", {"outcome": 5}, 400)
		after = self.call("GET", path)
		self.assertTrue(after["open"])
		self.assertEqual((after["state"], after["importance"]), (before["state"], before["importance"]))
		self.call("POST", path + "/close", {"outcome": "cancelled", "result": "not needed"})
		self.assertFalse(self.call("GET", path)["open"])
		self.call("POST", path + "/close", {}, 409)

	def test_quota_body_refuses_misleading_success(self):
		"""Non-finite or boolean percentages, unknown windows and unknown keys are refused instead of being stored or coerced."""
		path = "/providers/claude/quota"
		for pct in ("nan", "inf", True):
			self.call("PUT", path, {"remaining_pct": pct}, 422)
		self.call("PUT", path, {"remaining_pct": 50, "window": "yearly"}, 422)
		self.call("PUT", path, {"remaining_pct": 50, "window": 7}, 400)
		self.call("PUT", path, {"remaining_pct": 50, "note": ["x"]}, 400)
		self.call("PUT", path, {"remaining_pct": 50, "unexpected": 1}, 400)
		self.call("PUT", "/providers/unknown-provider/quota", {"remaining_pct": 50}, 404)
		self.call("PUT", path, {"remaining_pct": "50", "window": "daily", "resets_at": None, "note": "ok"})
		self.call("PUT", path, {"remaining_pct": 40})
		self.call("DELETE", path)
		self.call("DELETE", path)	# clearing an absent override stays a success

	def test_question_bodies_do_not_skip_the_revision_check(self):
		"""A misspelled revision key is a 400, not a silent write without the stale check; follow-ups and closes name their keys."""
		open_before = self.call("GET", "/questions/1")
		self.call("POST", "/questions/1/answer", {"answer": "a", "revison": 99}, 400)
		self.call("POST", "/questions/1/close", {"bogus": 1}, 400)
		self.call("POST", "/questions/1/close", {"reason": ["x"]}, 400)
		still = self.call("GET", "/questions/1")
		self.assertEqual((still["open"], still["revision"]), (True, open_before["revision"]))
		self.call("POST", "/questions/1/answer", {"answer": "a", "revision": still["revision"], "prompt": still.get("prompt"), "chosen": None})
		self.assertFalse(self.call("GET", "/questions/1")["open"])
		qid = self.call("POST", "/questions", {"text": "Author thread"}, 201)["question_id"]
		path = "/questions/%s/followup" % qid
		self.call("POST", path, {"text": "More", "extra": 1}, 400)
		self.call("POST", path, {"text": 5}, 400)
		self.call("POST", path, {"text": "More"})


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]])
