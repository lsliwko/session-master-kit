"""Dashboard wording rules that need no browser: ordinary words stay plain text, and an expired sign-in shows on the provider row."""
import json
from pathlib import Path
import shutil
import sys
import unittest
import os
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ledger_fixture as lf
import dashfix as F
from dash_request import Client


class Decisions(unittest.TestCase):
	"""What the page's data says for a message and for a provider."""
	@classmethod
	def setUpClass(cls):
		"""A project whose folder names are also ordinary words, and one question that uses them."""
		shutil.copytree(Path(F.SRC) / "session-master-kit", F.KIT, ignore=shutil.ignore_patterns("__pycache__", ".state", "plugins"))
		Path(F.ENV["HOME"]).mkdir()
		for folder in ("out", "Docs"):
			(Path(F.PROJ) / folder).mkdir(parents=True)
		lf.append(F.ENV["MASTER_LEDGER_FILE"], {"kind": "q", "id": 1, "event": "ask", "text": "Run it out of the box. Docs are done, see out."})
		isolated = patch.dict(os.environ, F.ENV)
		isolated.start()
		cls.addClassCleanup(isolated.stop)
		cls.client = Client(F.KIT)

	def test_ordinary_words_are_not_links(self):
		"""Words that happen to be folder names stay text in a question message."""
		_, _, raw = self.client.request("GET", "/api/v2/questions/1")
		parts = json.loads(raw)["data"]["messages"][0]["parts"]
		self.assertEqual("".join(p["text"] for p in parts), "Run it out of the box. Docs are done, see out.")
		self.assertEqual([p for p in parts if set(p) - {"text"}], [])

	def test_an_expired_sign_in_is_named_on_the_provider(self):
		"""A provider that needs a sign-in shows it as a danger label with its reason."""
		from smk.dashboard import api_panels
		view = api_panels._quota_view({"status": "login_required", "detail": "Sign in again"})
		self.assertEqual((view["label"], view["color"], view["details"], view["show_details"]), ("Login required", "danger", ["Sign in again"], True))


if __name__ == "__main__":
	unittest.main()
