#!/usr/bin/env python3
"""Provider compaction counts and the dashboard Context window contract."""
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


def write_rows(path, *rows):
	"""Append JSON records to PATH with their JSONL terminators."""
	with path.open('a', encoding='utf-8') as stream:
		for row in rows:
			stream.write(json.dumps(row) + '\n')


def boundary(before=120000, after=17000):
	"""Return a Claude compaction boundary with known token sizes."""
	return {'type': 'system', 'subtype': 'compact_boundary', 'timestamp': '2026-12-14T12:34:56Z',
	        'compactMetadata': {'trigger': 'auto', 'preTokens': before, 'postTokens': after}}


def summary(provider, folder, path, sid='master-id', log=None):
	"""Read a fixture session by path using its provider's public interface."""
	return provider.compaction_summary(str(folder), sid, str(path) if path else None, str(log) if log else None)


class CompactionTests(unittest.TestCase):
	"""Exercise transcript parsing and panel data without provider processes."""

	def setUp(self):
		"""Use a private directory for the transcript and state fixtures."""
		directory = tempfile.TemporaryDirectory()
		self.addCleanup(directory.cleanup)
		self.folder = Path(directory.name)
		self.transcript = self.folder / 'master-id.jsonl'
		self.claude = D.P.get_provider('claude')
		self.gpt = D.P.get_provider('gpt')

	def test_context_panel_count(self):
		"""Expose the active session count and latest metadata in panel JSON."""
		write_rows(self.transcript, boundary())
		lock = {'provider': 'claude', 'session_id': 'master-id'}
		rows = [{'kind': 'session', 'session': 'master-id', 'provider': 'claude', 'file': str(self.transcript)},
		        {'kind': 'session', 'session': 'unrelated', 'provider': 'claude', 'file': str(self.folder / 'other.jsonl')}]
		live = {'_lock': lock, '_agents': {}, '_inbox': ([], 0)}
		with mock.patch.object(D.M, 'STATE', str(self.folder)):
			context = D._context_part(live, rows, [], quick=True)[0]
		from dashboard_api_v2 import _panel_context
		panel = _panel_context({'context': context}, [])['context']
		self.assertEqual(panel.get('compaction_count'), 1)
		self.assertEqual(panel.get('last_compaction'), {'timestamp': '2026-12-14T12:34:56Z', 'pre_tokens': 120000, 'post_tokens': 17000})

	def test_claude_records_and_zero(self):
		"""Count only boundaries belonging to the selected session and allow old metadata."""
		write_rows(self.transcript, {'type': 'user', 'message': json.dumps(boundary())},
		           {'type': 'tool_result', 'subtype': 'compact_boundary', 'content': boundary()},
		           dict(boundary(), isSidechain=True), ['malformed shape'])
		self.assertEqual(summary(self.claude, self.folder, self.transcript), (0, None))
		write_rows(self.transcript, boundary(), {'type': 'system', 'subtype': 'compact_boundary', 'compactMetadata': []})
		self.assertEqual(summary(self.claude, self.folder, self.transcript),
		                 (2, {'timestamp': None, 'pre_tokens': None, 'post_tokens': None}))

	def test_cold_session_and_unknown(self):
		"""Resolve a Claude session before stats have been recorded and hide an unavailable count."""
		write_rows(self.transcript, boundary(after=0))
		live = {'_lock': {'provider': 'claude', 'session_id': 'master-id'}, '_agents': {}, '_inbox': ([], 0)}
		with mock.patch.dict(os.environ, {'CLAUDE_TRANSCRIPTS_DIR': str(self.folder)}), mock.patch.object(D.M, 'STATE', str(self.folder)):
			context = D._context_part(live, [], [], quick=True)[0]
			self.assertEqual(context['compaction_count'], 1)
			self.assertEqual(context['last_compaction']['post_tokens'], 0)
			live['_lock']['session_id'] = 'different-id'
			rows = [{'kind': 'session', 'session': 'master-id', 'provider': 'claude', 'file': str(self.transcript)}]
			self.assertIsNone(D._context_part(live, rows, [])[0]['compaction_count'])
			live['_lock']['provider'] = 'gemini'
			live['_lock']['session_id'] = 'master-id'
			self.assertIsNone(D._context_part(live, rows, [])[0]['compaction_count'])

	def test_subagent_context(self):
		"""An agent's own transcript has its own count, independent of the master session."""
		child = self.folder / 'master-id' / 'subagents' / 'agent-child.jsonl'
		child.parent.mkdir(parents=True)
		write_rows(self.transcript, boundary())
		write_rows(child, dict(boundary(), isSidechain=True), dict(boundary(), isSidechain=True))
		live = {'_lock': {'provider': 'claude', 'session_id': 'master-id'},
		        '_agents': {'child': {'agent_id': 'child'}}, '_inbox': ([], 0)}
		rows = [{'kind': 'session', 'session': 'master-id', 'provider': 'claude', 'file': self.transcript.name},
		        {'kind': 'agent', 'session': 'master-id', 'provider': 'claude', 'file': str(child.relative_to(self.folder))}]
		with mock.patch.dict(os.environ, {'CLAUDE_TRANSCRIPTS_DIR': str(self.folder)}), mock.patch.object(D.M, 'STATE', str(self.folder)):
			context = D._context_part(live, rows, [])[0]
		self.assertEqual(context['compaction_count'], 1)
		self.assertEqual(context['subagents'][0]['compaction_count'], 2)

	def test_codex_rollout(self):
		"""Count both observed Codex record types, deduplicating explicitly linked records."""
		folder = self.folder / '2026' / '12' / '15'
		folder.mkdir(parents=True)
		path = folder / 'rollout-2026-12-15T12-00-00-master-id.jsonl'
		stamp = '2026-12-15T12:00:00Z'
		response = {'type': 'compaction', 'id': 'compaction-id', 'encrypted_content': 'opaque'}
		write_rows(path, {'type': 'session_meta', 'payload': {'cwd': str(self.folder)}},
		           {'type': 'response_item', 'payload': {'type': 'function_call_output', 'output': json.dumps(response)}},
		           {'type': 'event_msg', 'payload': {'type': 'context_compacted'}},
		           {'type': 'response_item', 'payload': response, 'timestamp': stamp},
		           {'type': 'compacted', 'payload': {'compaction_response_id': response['id']}})
		with mock.patch.dict(os.environ, {'CODEX_TRANSCRIPTS_DIR': str(self.folder)}):
			self.assertEqual(summary(self.gpt, self.folder, None),
			                 (1, {'timestamp': stamp, 'pre_tokens': None, 'post_tokens': None}))
		write_rows(path, {'type': 'compacted', 'payload': {'message': '', 'replacement_history': []}, 'timestamp': '2026-12-15T12:30:00Z'})
		count, latest = summary(self.gpt, self.folder, path)
		self.assertEqual(count, 2)
		self.assertEqual(latest['timestamp'], '2026-12-15T12:30:00Z')

	def test_completed_hook_fallback(self):
		"""Count post hooks for this session only and keep pre/post/reinject from double counting."""
		log = self.folder / D.CT.COMPACTIONS_FILE
		write_rows(log, {'event': 'pre', 'session_id': 'master-id', 'context': 12345, 'ts': 1},
		           {'event': 'pre', 'session_id': 'other-id', 'context': 40000, 'ts': 2},
		           {'event': 'post', 'session_id': 'other-id', 'ts': 3})
		self.assertIsNone(summary(self.claude, self.folder, self.transcript, log=log))
		write_rows(log, {'event': 'post', 'session_id': 'master-id', 'ts': 4},
		           {'event': 'reinject', 'session_id': 'master-id', 'ts': 5},
		           {'event': 'pre', 'session_id': 'master-id', 'context': 60000, 'ts': 6})
		self.assertEqual(summary(self.claude, self.folder, self.transcript, log=log),
		                 (1, {'timestamp': '1970-01-01T00:00:04+00:00', 'pre_tokens': 12345, 'post_tokens': None}))
		write_rows(self.transcript, boundary())
		self.assertEqual(summary(self.claude, self.folder, self.transcript, log=log)[1]['pre_tokens'], 120000)

	def test_only_appended_lines_are_decoded(self):
		"""An unchanged file is not reopened and a resumed file is read at the prior offset."""
		padding = {'type': 'tool_result', 'content': 'x' * 32768}
		write_rows(self.transcript, *([padding] * 64), boundary())
		previous_end = self.transcript.stat().st_size
		count, detail = summary(self.claude, self.folder, self.transcript)
		self.assertEqual(count, 1)
		detail['post_tokens'] = 0
		with mock.patch('builtins.open', wraps=open) as opened:
			self.assertEqual(summary(self.claude, self.folder, self.transcript)[1]['post_tokens'], 17000)
			opened.assert_not_called()
		write_rows(self.transcript, boundary(after=22222))
		with self.transcript.open('rb') as stream, mock.patch('builtins.open', return_value=mock.MagicMock()) as opened:
			reader = opened.return_value.__enter__.return_value
			reader.seek.side_effect = stream.seek
			reader.readline.side_effect = stream.readline
			count, latest = summary(self.claude, self.folder, self.transcript)
			reader.seek.assert_called_once_with(previous_end)
			reader.readline.assert_called_once()
		self.assertEqual((count, latest['post_tokens']), (2, 22222))

	def test_partial_lines_and_replacement(self):
		"""Retry partial records on append, and reset the count after truncation or replacement."""
		write_rows(self.transcript, boundary())
		encoded = json.dumps(boundary()).encode('utf-8')
		with self.transcript.open('ab') as stream:
			stream.write(b'not json\n' + encoded[:42])
		self.assertEqual(summary(self.claude, self.folder, self.transcript)[0], 1)
		with self.transcript.open('ab') as stream:
			stream.write(encoded[42:] + b'\n')
		self.assertEqual(summary(self.claude, self.folder, self.transcript)[0], 2)
		self.transcript.write_bytes(b'{}\n')
		self.assertEqual(summary(self.claude, self.folder, self.transcript), (0, None))
		replacement = self.folder / 'replacement.jsonl'
		write_rows(replacement, boundary())
		os.replace(replacement, self.transcript)
		self.assertEqual(summary(self.claude, self.folder, self.transcript)[0], 1)

	def test_panel_markup(self):
		"""Bind the text, tooltip and unknown-state visibility to both gauges in the wrapping layout."""
		assets = ROOT / 'session-master-kit' / 'assets' / 'v2'
		panel = (assets / 'index.html').read_text(encoding='utf-8').split('data-panel="context"')[1].split('data-panel="efficiency"')[0]
		self.assertIn('d-flex flex-wrap align-items-baseline', panel)
		for row in ('c()', 'a'):
			self.assertIn('x-show="%s.compaction_count != null && !(%s.compaction_count > 0 && %s.compaction_key)"' % (row, row, row), panel)
			self.assertIn('x-text="compactionText(%s.compaction_count)"' % row, panel)
			self.assertIn(':title="compactionTitle(%s.last_compaction)"' % row, panel)


if __name__ == '__main__':
	unittest.main()
