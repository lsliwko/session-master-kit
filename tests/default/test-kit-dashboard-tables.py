#!/usr/bin/env python3
"""Dashboard tables and answers: every table sorts by its headers in the page, the project selectors follow the list of projects,
SQLite names and leftovers, and every API answer is encoded once.
Usage: python3 -I test-kit-dashboard-tables.py [KIT_ROOT]"""
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper; a direct run gets folders of its own)
sys.path.pop(0)

ROOT = Path(sys.argv.pop() if len(sys.argv) > 1 else Path(__file__).resolve().parents[2])
KIT = ROOT / "session-master-kit"
ASSETS = KIT / "assets" / "v2"
HARNESS = next(node.value.value for node in ast.parse(Path(__file__).with_name("test-kit-project-names.py").read_text(encoding="utf-8")).body
               if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "PAGE_HARNESS")
sys.path.insert(0, str(KIT))


class Page(unittest.TestCase):
	"""The page's own functions, run by node."""

	def node(self, body):
		"""Run JavaScript with node and return the result; skip without node."""
		node = shutil.which("node")
		if not node:
			self.skipTest("node is not installed")
		with tempfile.TemporaryDirectory() as folder:
			script = Path(folder, "page.js")
			script.write_text(HARNESS + body, encoding="utf-8")
			done = subprocess.run([node, str(script), str(ASSETS / "app.js")], capture_output=True, text=True, timeout=60)
		self.assertEqual(done.returncode, 0, done.stderr)
		return json.loads(done.stdout)

	def test_every_table_sorts(self):
		"""Each table of the page names its sorting, with one value for each header cell."""
		page = (ASSETS / "index.html").read_text(encoding="utf-8")
		self.assertFalse(re.search(r"<table[^\n]*</", (ASSETS / "app.js").read_text(encoding="utf-8")), "a table built in code has no header sorting")
		columns = self.node("print(Object.fromEntries(Object.entries(vm.runInContext('TABLE_COLUMNS', stub)).map(([k, v]) => [k, v.length])));")
		tables = re.findall(r"(<table\b.*?)</thead>", page, re.S)
		self.assertEqual(len(tables), page.count("<table"))
		for table in tables:
			named = re.search(r'''x-sorting="'([a-z-]+)''', table)
			self.assertTrue(named, "a table without sorting: " + table[:120])
			self.assertEqual(len(re.findall(r"<th[ >]", table)), columns[named[1].rstrip(":")], named[1])

	def test_header_sorting(self):
		"""First view as before; numbers by value, empty last both ways, equal rows stay; options and headers show one setting."""
		out = self.node("""
const p = page(META, {});
const rows = [{agent: 'b10', daily_tokens: 9, weekly_tokens: 1}, {agent: 'other (2 more)', daily_tokens: 500, weekly_tokens: 500},
  {agent: 'b9', daily_tokens: 100, weekly_tokens: 3}, {agent: 'a', daily_tokens: null, weekly_tokens: 2}, {agent: 'c', daily_tokens: 9, weekly_tokens: 0}];
p.$nextTick = () => {};
const names = () => p.sorted(rows, 'agents').map(r => r.agent);
const out = {first: names(), state: p.sortState('agents'), option: p.sortOption('agents'), history: p.sorted([{time: 'x'}], 'history').length, plain: p.sortState('history')};
p.headerSort('agents', 2); out.up = names(); out.upState = p.sortState('agents'); out.custom = p.sortOption('agents');
p.headerSort('agents', 2); out.down = names(); out.asOption = p.sortOption('agents');
p.headerSort('agents', 0); out.byName = names(); out.nameOption = p.sortOption('agents');
p.setSortOption('agents', 'weekly'); out.back = names(); out.backState = p.sortState('agents');
p.headerSort('agents', 3); out.flip = p.sortState('agents');
out.partial = [p.partialNote('locks'), p.partialNote('db-tables')];
print(out);
""")
		rest = "other (2 more)"
		self.assertEqual(out["first"], ["b9", "a", "b10", "c", rest])
		self.assertEqual((out["state"], out["option"], out["plain"]), (None, "weekly", None))
		self.assertEqual(out["up"], ["b10", "c", "b9", "a", rest])
		self.assertEqual(out["down"], ["b9", "b10", "c", "a", rest])
		self.assertEqual((out["upState"], out["custom"], out["asOption"]), ([2, 1], "", "daily"))
		self.assertEqual((out["byName"], out["nameOption"]), (["a", "b9", "b10", "c", rest], "agent"))
		self.assertEqual((out["back"], out["backState"], out["flip"]), (out["first"], [3, -1], [3, 1]))
		self.assertEqual(out["partial"], ["", ""])

	def test_new_project_while_open(self):
		"""A project added, then renamed, then removed: the selectors follow, the chosen filter and an open form keep their values."""
		out = self.node("""
const p = page(META, {tasks: {project: 'Beta-Site'}, agents: {project: 'Beta-Site'}});
p.$nextTick = () => {};
p.modal = {projects: p.projectNames('Alpha App', true), adding: true, form: {project: 'Alpha App', title: 'half written'}};
const list = () => p.projectOptions('tasks').map(x => x.id);
const next = (version, names, projects) => ({...META, projects_version: version, project_names: names, projects, machine_projects: {}});
const added = [...META.project_names, {name: 'New One', key: 'new', folder: true, aliases: []}];
p.applyProjects(next('1', added, {...META.projects, new: 'New One'}));
const out = {added: list(), form: p.modal.projects.includes('New One'), title: p.modal.form.title, chosen: p.projectChoice('tasks')};
p.applyProjects(next('2', added.map(x => x.key === 'beta' ? {...x, name: 'Gamma', aliases: []} : x), {...META.projects, beta: 'Gamma'}));
out.renamed = [p.projectChoice('tasks'), p.projectChoice('agents'), list().includes('Beta-Site')];
p.applyProjects(next('3', META.project_names.slice(0, 2), {home: 'x'}));
out.removed = [p.projectChoice('tasks'), list()];
print(out);
""")
		self.assertIn("New One", out["added"])
		self.assertEqual((out["form"], out["title"], out["chosen"]), (True, "half written", "Beta-Site"))
		self.assertEqual(out["renamed"], ["Gamma", "Gamma", False])
		self.assertEqual(out["removed"], ["", ["Alpha App", "Tool Box"]])


class Server(unittest.TestCase):
	"""The server's side."""

	def test_encoded_once(self):
		"""The bytes of a /panels answer are those of one plain encoding, and the panel data is not encoded again."""
		from smk.dashboard import api_core
		data = {"b": [1, 2.5, None, "\u00e9"], "a": {"z": 1}}
		whole = {"generated_at": "t", "panels": {"x": {"version": "v", "data": data}, "y": {"version": "w", "unchanged": True}}}
		answer = api_core.Panels(whole, {"x": api_core.encode_json(data)})
		self.assertEqual(answer.encode(), json.dumps(whole, separators=(",", ":")).encode())
		with patch.object(api_core, "encode_json", wraps=api_core.encode_json) as encode:
			answer.encode()
		self.assertNotIn(data, [call.args[0] for call in encode.call_args_list])
		with patch.object(api_core, "MAX_JSON", 20), self.assertRaises(api_core.ApiError):
			answer.encode()

	def test_database_names(self):
		"""Plain names, paths relative to the project, and the leftover mark for unused files outside .smk/db."""
		from smk.dashboard import metrics_sqlite
		with tempfile.TemporaryDirectory() as top:
			top = os.path.realpath(top)
			master = SimpleNamespace(PROJECTS=None, PROJECT=top)
			with patch.object(metrics_sqlite, "shared", SimpleNamespace(M=master)):
				def show(rel, parts, used):
					"""Describe one database path."""
					return metrics_sqlite._describe(rel, os.path.join(top, *parts), used)
				self.assertEqual(show("code.sqlite", (".smk", "db", "code.sqlite"), True),
				                 {"label": "Code search", "rel_path": ".smk/db/code.sqlite", "leftover": False})
				self.assertEqual(show("ledger/0123456789abcdef.sqlite", (".smk", "db", "0123456789abcdef.sqlite"), True)["label"], "Ledger")
				self.assertEqual(show("docs.sqlite", ("elsewhere", "docs.sqlite"), False)["leftover"], True)
				self.assertEqual(show("helper/own.sqlite", ("elsewhere", "own.sqlite"), True), {"label": "Embeddings", "rel_path": "elsewhere/own.sqlite", "leftover": False})


if __name__ == "__main__":
	unittest.main()
