#!/usr/bin/env python3
"""MCP share of the master's context: Claude transcript estimate and the Context window warning against its limit."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith('-') else Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / 'session-master-kit'))
import dashboard as D
from smk.dashboard import snapshot_parts


def write_rows(path, *rows):
	"""Append JSON records to PATH with their JSONL terminators."""
	with path.open('a', encoding='utf-8') as stream:
		for row in rows:
			stream.write(json.dumps(row) + '\n')


def attachment(kind, **fields):
	"""Return a Claude transcript attachment record of KIND."""
	return {'type': 'attachment', 'attachment': dict(fields, type=kind)}


def tool(name, size=0):
	"""Return a tool schema whose description has SIZE characters."""
	return {'name': name, 'description': 'd' * size, 'input_schema': {'type': 'object'}}


def tokens(chars):
	"""The kit's estimate for CHARS characters."""
	return (chars + 3) // 4


NAMES = ['mcp__big__run', 'mcp__big__stop: Stops the run.', 'mcp__small__ping', 'Monitor']
BLOCK = '## big\n' + 'i' * 2000
SCHEMAS = [tool('mcp__big__run', 12000), tool('Read', 500), tool('mcp__small__ping', 40)]
BIG_TOOLS = len('mcp__big__run') + 1 + len('mcp__big__stop: Stops the run.') + 1 + len(json.dumps(SCHEMAS[0]))
BIG = tokens(BIG_TOOLS + len(BLOCK))
SMALL_SCHEMA = tokens(len(json.dumps(SCHEMAS[2])))
SMALL = tokens(len('mcp__small__ping') + 1 + len(json.dumps(SCHEMAS[2])))


class McpLoadTests(unittest.TestCase):
	"""Exercise the provider estimate and the panel field without provider processes."""

	def setUp(self):
		"""Use a private transcript folder and a clean configuration."""
		directory = tempfile.TemporaryDirectory()
		self.addCleanup(directory.cleanup)
		self.folder = Path(directory.name)
		self.transcript = self.folder / 'master-id.jsonl'
		self.claude = D.P.get_provider('claude')
		for patch in (mock.patch.dict(os.environ, {'CLAUDE_TRANSCRIPTS_DIR': str(self.folder)}),
		              mock.patch.object(D.M, 'STATE', str(self.folder)), mock.patch.object(D.M, 'CONFIG', {})):
			patch.start()
			self.addCleanup(patch.stop)

	def session(self):
		"""Write a session with deferred names, server instructions and a tool snapshot."""
		write_rows(self.transcript, {'type': 'user', 'message': {'content': 'mcp__fake__tool in text only'}},
		           attachment('deferred_tools_delta', addedNames=[n.split(':')[0] for n in NAMES], addedLines=NAMES, removedNames=[]),
		           attachment('mcp_instructions_delta', addedNames=['big'], addedBlocks=[BLOCK], removedNames=[]),
		           attachment('prompt_snapshot', leadingTools=['mcp__big__run']),
		           attachment('prompt_snapshot', tools=SCHEMAS))

	def load(self, limit=None):
		"""The Context panel's `mcp_load` for the master session, with main_context.mcp_warn_tokens = LIMIT when given."""
		config = {} if limit is None else {'main_context': {'mcp_warn_tokens': limit}}
		live = {'_lock': {'provider': 'claude', 'session_id': 'master-id'}, '_agents': {}, '_inbox': ([], 0)}
		with mock.patch.object(D.M, 'CONFIG', config):
			context = D._context_part(live, [], [], quick=True)[0]
		from dashboard_api_v2 import _panel_context
		return _panel_context({'context': context}, [])['context']['mcp_load']

	def test_estimate_per_server(self):
		"""Names, instructions and always-loaded schemas count; other tools and plain text do not."""
		self.session()
		answer = self.claude.mcp_context(str(self.folder), 'master-id')
		self.assertEqual(answer, {'tokens': BIG + SMALL, 'estimate': True, 'servers': [
			{'name': 'big', 'tokens': BIG, 'tools': 2}, {'name': 'small', 'tokens': SMALL, 'tools': 1}]})

	def test_above_limit_warns(self):
		"""Above the default 3,000 tokens one warning names the total and the largest servers."""
		self.session()
		self.assertGreater(BIG + SMALL, 3000)
		load = self.load()
		self.assertEqual((load['tokens'], load['limit']), (BIG + SMALL, 3000))
		self.assertEqual(load['warning'], 'MCP servers add about %.1fk tokens to every request (limit 3.0k). Largest: big %.1fk, small %d.'
		                 % ((BIG + SMALL) / 1000.0, BIG / 1000.0, SMALL))
		self.assertIn('Switch off the MCP servers', load['advice'])

	def test_equal_and_below_limit_are_quiet(self):
		"""At or below the limit the panel keeps the measurement but shows no warning."""
		self.session()
		for limit in (BIG + SMALL, BIG + SMALL + 1):
			load = self.load(limit)
			self.assertEqual((load['tokens'], load['limit'], load['warning'], load['advice']), (BIG + SMALL, limit, None, None))

	def test_limit_from_config(self):
		"""The limit comes from main_context.mcp_warn_tokens; 0 turns the warning off, an invalid value keeps the default."""
		self.session()
		self.assertIn('(limit 100)', self.load(100)['warning'])
		self.assertIsNone(self.load(0)['warning'])
		for invalid in ('5000', -1, 2.5, True):
			self.assertEqual(self.load(invalid)['limit'], 3000)

	def test_not_measurable(self):
		"""No MCP records, no transcript or a provider without a reader: no value and no warning."""
		self.assertIsNone(self.load())
		write_rows(self.transcript, {'type': 'user', 'message': {'content': 'hello'}})
		self.assertIsNone(self.load())
		self.session()
		self.assertIsNone(D.P.get_provider('gemini').mcp_context(str(self.folder), 'master-id'))
		self.assertIsNone(D.P.get_provider('gpt').mcp_context(str(self.folder), 'master-id'))

	def test_zero_is_measured(self):
		"""A session whose records list no MCP tools reports 0 tokens, not an unknown value."""
		write_rows(self.transcript, attachment('deferred_tools_delta', addedNames=['Monitor'], addedLines=['Monitor'], removedNames=[]))
		load = self.load()
		self.assertEqual((load['tokens'], load['servers'], load['warning']), (0, [], None))

	def test_changes_during_the_session(self):
		"""Removals, a new tool snapshot, compaction boundaries, sidechains and appended lines update the estimate."""
		self.session()
		first = self.claude.mcp_context(str(self.folder), 'master-id')['tokens']
		write_rows(self.transcript, attachment('mcp_instructions_delta', addedNames=[], addedBlocks=[], removedNames=['big']),
		           dict(attachment('mcp_instructions_delta', addedNames=['side'], addedBlocks=['s' * 4000]), isSidechain=True))
		self.assertEqual(self.claude.mcp_context(str(self.folder), 'master-id')['tokens'], first - BIG + tokens(BIG_TOOLS))
		write_rows(self.transcript, attachment('prompt_snapshot', tools=[tool('mcp__small__ping', 40)]),
		           {'type': 'system', 'subtype': 'compact_boundary', 'compactMetadata': {}})
		self.assertEqual(self.claude.mcp_context(str(self.folder), 'master-id'),
		                 {'tokens': SMALL_SCHEMA, 'estimate': True, 'servers': [{'name': 'small', 'tokens': SMALL_SCHEMA, 'tools': 1}]})
		write_rows(self.transcript, attachment('deferred_tools_delta', addedLines=['mcp__small__ping'], removedNames=[]),
		           attachment('deferred_tools_delta', addedLines=[], removedNames=['mcp__small__ping']))
		self.assertEqual(self.claude.mcp_context(str(self.folder), 'master-id')['servers'][0]['tokens'], SMALL_SCHEMA)

	def test_panel_markup(self):
		"""The Context window shows the warning text and advice as one notice."""
		page = (ROOT / 'session-master-kit' / 'assets' / 'v2' / 'index.html').read_text(encoding='utf-8')
		self.assertIn('data-mcp-warning', page)
		self.assertIn('c().mcp_load.warning', page)
		self.assertIn('c().mcp_load.advice', page)
		self.assertEqual(snapshot_parts.MCP_WARN_TOKENS, 3000)


if __name__ == '__main__':
	unittest.main()
