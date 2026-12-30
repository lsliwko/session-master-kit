"""Question search through the socket-free dashboard API using a disposable ledger."""
import json
import os
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import patch
from urllib.parse import urlencode
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ledger_fixture import legacy
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashfix as F
from dash_request import Client


class QuestionSearch(unittest.TestCase):
	"""Exercise question search across threads, projects and input validation."""
	@classmethod
	def setUpClass(cls):
		"""Install a fixture kit and seed searchable questions, replies and archived records."""
		shutil.copytree(Path(F.SRC) / "session-master-kit", F.KIT,
		                ignore=shutil.ignore_patterns("__pycache__", ".state", "plugins"))
		Path(F.ENV["HOME"]).mkdir()
		(Path(F.TMP) / "other").mkdir()
		Path(F.KIT, "session-master-config.json").write_text(json.dumps({
			"projects": {"other": {"folder": "../other"}}
		}), encoding="utf-8")
		F.write_jsonl(F.ENV["MASTER_LEDGER_FILE"], [])
		os.environ.update(F.ENV)
		cls.client = Client(F.KIT)
		from smk.ledger import records, revisions
		state, rows = revisions.State(), []

		def append(n, action, text, **fields):
			"""Convert a question event into a revision and apply it to the fixture state."""
			event = dict(kind="q", id=n, event=action, text=text, date="2020-01-01",
			             project_id="home", **fields)
			row = records.command(state, [event], staged=True)
			state.apply(row)
			rows.append(row)

		append(1, "add", "Which design?", title="Copper bridge")
		append(2, "ask", "Bridge plans?", title="Planning")
		append(2, "reply", "We could use copper here.")
		append(2, "followup", "Choose a material.")
		append(2, "reply", "The design is ready.")
		append(3, "add", "Copper copper copper.", title="Materials")
		append(4, "add", "Consider this.", title="Archived")
		append(4, "answer", "Use the copper bridge.")
		archive = legacy(state, by="fixture", project="home", ts="2020-01-02",
		                          op="archive", put={"archive/Q4": {"project_id": "home"}})
		state.apply(archive)
		rows.append(archive)
		other = dict(kind="q", id=5, event="add", title="Other plan", topic="Copper bridge",
		             text="Choose a design.", project_id="other", project="other", date="2020-01-01")
		rows.append(records.command(state, [other], staged=True))
		state.apply(rows[-1])
		append(6, "add", "<img src=x onerror=alert(1)> Straße", title="Literal text")
		cls.ledger = Path(F.ENV["MASTER_LEDGER_FILE"])
		cls.ledger.write_bytes(b"".join(revisions.encode(row) for row in rows))

	def request(self, path, expected=200):
		"""Fetch a question API endpoint and assert its HTTP status."""
		status, _, raw = self.client.request("GET", "/api/v2/questions" + path)
		self.assertEqual(status, expected, raw)
		return json.loads(raw)

	def search(self, query, **params):
		"""Return the question search results for the query and filters."""
		return self.request("/search?" + urlencode(dict(q=query, **params)))["data"]["items"]

	def test_rank_and_history(self):
		"""Coverage and phrases outrank repeated words; earlier replies and archives stay searchable."""
		from smk.dashboard import api_core
		before = self.ledger.read_bytes()
		with patch.object(api_core, "_live_snapshot", side_effect=AssertionError("search collected panels")):
			rows = self.search("  COPPER  bridge  ")
			self.assertEqual([row["id"] for row in rows], [5, 1, 4, 2, 3])
			self.assertEqual([row["turn"] for row in rows], ["author", "author", "closed", "answered", "author"])
			self.assertIn("copper bridge", rows[2]["snippet"])
			self.assertEqual(self.search("We could use copper here.")[0]["id"], 2)
			self.assertEqual(self.search("Q4")[0]["id"], 4)
		self.assertEqual(self.request("/4")["data"]["title"], "Archived")
		self.assertEqual(self.ledger.read_bytes(), before)

	def test_project_and_unicode(self):
		"""Verify project filtering, Unicode case folding and literal text searches."""
		self.assertEqual([row["id"] for row in self.search("copper bridge", project="home")], [1, 4, 2, 3])
		self.assertEqual([row["id"] for row in self.search("copper bridge", project="other")], [5])
		self.assertEqual(self.search("copper bridge", project="other")[0]["topic"], "Copper bridge")
		self.assertEqual(self.search("STRASSE")[0]["id"], 6)
		self.assertIn("<img", self.search("<img src=x onerror=alert(1)>")[0]["snippet"])
		self.assertEqual(self.search("unrelated"), [])

	def test_invalid_input(self):
		"""Verify malformed, unsupported or oversized search parameters return HTTP 400."""
		for query in ("", "?q=", "?q=++", "?q=x&q=", "?q=x&project=invalid",
		              "?q=x&unexpected=1", "?q=" + "a" * 4001):
			with self.subTest(query=query[:80]):
				self.request("/search" + query, 400)


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]])
