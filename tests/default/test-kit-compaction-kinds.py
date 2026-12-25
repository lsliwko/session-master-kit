#!/usr/bin/env python3
"""Compaction kinds (auto, self, manual, unknown): the Claude events, the entries saved in the log, the payload and context-tune."""
import contextlib
import io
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

tkit.load('master')	# the command modules take their project record from it
from smk.cli import context_tune
from smk.session import home

ASKED = {'kind': 'plugin', 'name': 'compact-on-request'}


def write_rows(path, *rows):
	"""Append JSON records to PATH, one per line."""
	with path.open('a', encoding='utf-8') as stream:
		for row in rows:
			stream.write(json.dumps(row) + '\n')


def stamp(n):
	"""Return the transcript time of minute N."""
	return '2026-12-14T12:%02d:00Z' % n


def boundary(n, trigger='manual', **extra):
	"""Return a Claude compaction boundary with the id b<N>."""
	return dict({'type': 'system', 'subtype': 'compact_boundary', 'uuid': 'b%d' % n, 'timestamp': stamp(n),
	             'compactMetadata': {'trigger': trigger, 'preTokens': 100000, 'postTokens': 20000}}, **extra)


def summary(n, origin=None, **extra):
	"""Return the summary row below the boundary b<N>."""
	row = {'type': 'user', 'isCompactSummary': True, 'parentUuid': 'b%d' % n}
	if origin is not None:
		row['origin'] = origin
	row.update(extra)
	return row


class KindTests(unittest.TestCase):
	"""Classify invented transcripts and keep the result in a log of its own."""

	def setUp(self):
		"""Use a private folder for the transcript, the log and the state."""
		directory = tempfile.TemporaryDirectory()
		self.addCleanup(directory.cleanup)
		self.folder = Path(directory.name)
		self.transcript = self.folder / 'master-id.jsonl'
		self.log = self.folder / D.CT.COMPACTIONS_FILE
		self.claude = D.P.get_provider('claude')
		environment = mock.patch.dict(os.environ, {'CLAUDE_TRANSCRIPTS_DIR': str(self.folder)})
		environment.start()
		self.addCleanup(environment.stop)

	def events(self):
		"""Read the event list of the fixture session."""
		return self.claude.compaction_events(str(self.folder), 'master-id', str(self.transcript), str(self.log))

	def kinds(self):
		"""Return the kinds of the event list."""
		return [e['kind'] for e in self.events()]

	def logged(self):
		"""Return the rows of the log."""
		return [json.loads(line) for line in self.log.read_text(encoding='utf-8').splitlines()] if self.log.exists() else []

	def save(self, events, sid='master-id'):
		"""Append what is to be saved to the log and return it."""
		rows = self.claude.compactions_to_save(str(self.log), sid, events)
		if rows:
			write_rows(self.log, *rows)
		return rows

	def test_each_kind_without_leaking(self):
		"""The trigger and the summary's origin give the kind; a self mark stays with its own boundary."""
		write_rows(self.transcript,
		           boundary(1), summary(1),
		           boundary(2), {'type': 'attachment'}, summary(2, ASKED),
		           boundary(3), summary(3, {'kind': 'human'}),
		           boundary(4, 'auto'), summary(4, ASKED),
		           boundary(5), summary(5, {'kind': 'plugin', 'name': 'other'}),
		           boundary(6), summary(6, {'kind': 'hook', 'name': 'compact-on-request'}),
		           boundary(7), summary(7, 'compact-on-request'),
		           boundary(8, 'other'), summary(8, ASKED),
		           boundary(9, None), summary(9))
		self.assertEqual(self.kinds(), ['manual', 'self', 'manual', 'auto', 'manual', 'manual', 'manual', 'unknown', 'unknown'])

	def test_only_the_summary_child_counts(self):
		"""A manual boundary without its summary row is unknown, whatever the rows around it carry."""
		write_rows(self.transcript,
		           boundary(1), {'type': 'user', 'parentUuid': 'b1', 'origin': ASKED},
		           {'type': 'assistant', 'isCompactSummary': True, 'parentUuid': 'b1', 'origin': ASKED},
		           summary(99, ASKED), summary(1, ASKED, parentUuid=['b1']),
		           {k: v for k, v in boundary(2).items() if k != 'uuid'},
		           {'type': 'user', 'isCompactSummary': True, 'origin': ASKED})
		self.assertEqual(self.kinds(), ['unknown', 'unknown'])

	def test_summary_written_later_and_sidechain(self):
		"""A later append of the summary classifies the boundary; sidechain boundaries stay out."""
		write_rows(self.transcript, boundary(1, isSidechain=True), summary(1, ASKED), boundary(2))
		self.assertEqual(self.kinds(), ['unknown'])
		write_rows(self.transcript, summary(2, ASKED))
		self.assertEqual(self.kinds(), ['self'])

	def test_a_caller_cannot_change_the_cached_event(self):
		"""A returned event is a copy of what was read from the transcript."""
		write_rows(self.transcript, boundary(1, 'auto'))
		self.events()[0]['pre_tokens'] = 1
		self.assertEqual(self.events()[0]['pre_tokens'], 100000)

	def test_only_history_rows_of_a_session_are_saved_entries(self):
		"""Rows of another event, and history rows without a session, are not entries."""
		row = dict(self.claude._compaction_detail(stamp(1)), event='history', provider='claude', session_id='master-id')
		write_rows(self.log, dict(row, event='other'), {k: v for k, v in row.items() if k != 'session_id'})
		self.assertIsNone(self.events())
		write_rows(self.log, row)
		self.assertEqual(len(self.events()), 1)

	def test_saved_entries_survive_the_transcript(self):
		"""Saved entries replace the missing transcript with their kinds and details; only new hook pairs are added."""
		write_rows(self.transcript, boundary(1), summary(1, ASKED), boundary(2), summary(2))
		events = self.events()
		self.assertEqual(len(self.save(events)), 2)
		self.assertEqual(self.save(events), [])	# nothing is written twice
		write_rows(self.log, {'event': 'history', 'provider': 'claude', 'session_id': 'other-id', 'timestamp': stamp(30), 'kind': 'self'},
		           {'event': 'history', 'provider': 'claude', 'session_id': 'master-id', 'kind': 'self'},
		           {'event': 'history', 'provider': 'gemini', 'session_id': 'master-id', 'timestamp': stamp(31), 'kind': 'self'})
		epoch = D.P._iso_to_epoch(stamp(2))
		for offset, trigger in ((30, 'manual'), (600, 'auto'), (900, 'manual')):
			write_rows(self.log, {'event': 'pre', 'session_id': 'master-id', 'trigger': trigger, 'ts': epoch + offset - 1},
			           {'event': 'post', 'session_id': 'master-id', 'ts': epoch + offset})
		write_rows(self.log, {'event': 'post', 'session_id': 'master-id', 'ts': 'not a time'})
		self.transcript.unlink()
		later = self.events()
		self.assertEqual([e['kind'] for e in later], ['self', 'manual', 'auto', 'unknown'])
		self.assertEqual(later[0], events[0])
		later[0]['kind'] = 'changed'
		self.assertEqual(self.events()[0]['kind'], 'self')

	def test_saved_order_and_newest_row(self):
		"""Saved entries come oldest first, and the last row of a time wins."""
		rows = [dict(self.claude._compaction_detail(stamp(n)), event='history', provider='claude', session_id='master-id') for n in (5, 3)]
		write_rows(self.log, *rows, dict(rows[1], kind='manual'))
		self.assertEqual([(e['timestamp'], e['kind']) for e in self.events()], [(stamp(3), 'manual'), (stamp(5), 'unknown')])

	def test_unknown_is_completed_never_overwritten(self):
		"""An entry saved as unknown is completed once; a known kind stays; a session without any kind writes nothing."""
		detail = self.claude._compaction_detail
		unknown, manual = detail(stamp(1)), dict(detail(stamp(1)), kind='manual')
		auto = detail(stamp(2), trigger='auto')
		self.assertEqual(auto['kind'], 'auto')
		self.assertEqual(self.save([unknown]), [])
		self.assertEqual([r['kind'] for r in self.save([unknown, auto])], ['unknown', 'auto'])
		self.assertEqual(self.save([unknown, auto]), [])
		self.assertEqual([(r['event'], r['provider'], r['session_id'], r['kind']) for r in self.save([manual, auto])],
		                 [('history', 'claude', 'master-id', 'manual')])
		self.assertEqual(self.save([unknown, auto]), [])
		self.assertEqual(self.save([dict(manual, kind='self'), auto]), [])
		self.assertEqual(self.save([dict(auto, timestamp=None)]), [])
		self.assertEqual(self.save([auto], sid=None), [])
		self.assertEqual(self.claude.compactions_to_save(None, 'master-id', [auto]), [])

	def test_dashboard_saves_and_counts_kinds(self):
		"""Reading the context panel saves the entries; the history payload counts every kind over all entries."""
		write_rows(self.transcript, boundary(1, 'auto'), boundary(2), summary(2, ASKED), boundary(3), summary(3), boundary(4),
		           boundary(5, 'auto'))
		live = {'_lock': {'provider': 'claude', 'session_id': 'master-id'}, '_agents': {}, '_inbox': ([], 0)}
		with mock.patch.object(D.M, 'STATE', str(self.folder)), mock.patch.object(D.M, 'PROJECT', str(self.folder)):
			D._context_part(live, [], [], quick=True)
			D._context_part(live, [], [], quick=True)
			self.assertEqual([(r['event'], r['kind']) for r in self.logged()],
			                 [('history', k) for k in ('auto', 'self', 'manual', 'unknown', 'auto')])
			source = ('claude', 'master-id', str(self.transcript), str(self.log))
			with mock.patch.dict(D._COMPACTION_SOURCES, {'master': source}, clear=True):
				data = D.compaction_history('master', 1)
		self.assertEqual(data['summary']['kinds'], {'auto': 2, 'self': 1, 'manual': 1, 'unknown': 1})
		self.assertEqual(data['summary']['count'], 5)

	def test_dashboard_lists_every_compaction_without_a_limit(self):
		"""The page asks without a limit and gets every entry; a limit still cuts and says so."""
		write_rows(self.transcript, *(dict(boundary(n % 60, uuid="m%d" % n), timestamp="2026-12-14T%02d:%02d:00Z" % (n // 60, n % 60))
		                              for n in range(230)))
		source = ('claude', 'master-id', str(self.transcript), str(self.log))
		from smk.dashboard import api_reads
		with mock.patch.object(D.M, 'PROJECT', str(self.folder)), mock.patch.dict(D._COMPACTION_SOURCES, {'master': source}, clear=True):
			every = api_reads.get_compactions(None, {})
			some = api_reads.get_compactions(None, {'limit': ['7']})
		self.assertEqual((len(every['entries']), every['summary']['count'], every['truncated']), (230, 230, False))
		self.assertEqual((len(some['entries']), some['truncated']), (7, True))

	def history(self, *args, folders=None):
		"""Run `context-tune --history` on the private state and return its lines."""
		output = io.StringIO()
		claude = context_tune.P.provider('claude')	# the command's own registry: a symlinked checkout loads a second one
		projects = mock.Mock(rows=dict.fromkeys(folders or {}), folder=lambda key: str((folders or {})[key]))
		claude_dir = lambda project: str(self.folder / 'claude' / Path(project).name)
		environment = {k: v for k, v in os.environ.items() if k != 'CLAUDE_TRANSCRIPTS_DIR'}
		environment['CODEX_TRANSCRIPTS_DIR'] = str(self.folder / 'codex')
		with mock.patch.object(home, 'STATE', str(self.folder)), mock.patch.object(home, 'PROJECT', str(self.folder / 'first')), \
		     mock.patch.object(home, 'PROJECTS', projects if folders else None), mock.patch.dict(os.environ, environment, clear=True), \
		     mock.patch.object(claude, 'transcript_dir', side_effect=claude_dir), \
		     mock.patch.object(claude, '_own', return_value=True), contextlib.redirect_stdout(output):
			self.assertEqual(context_tune.context_tune_cmd(['--history', *args]), 0)
		return output.getvalue().splitlines()

	def project_transcript(self, project, sid, *rows):
		"""Write a Claude transcript of the session SID of the project PROJECT."""
		path = self.folder / 'claude' / project / (sid + '.jsonl')
		path.parent.mkdir(parents=True, exist_ok=True)
		write_rows(path, *rows)
		return path

	def pre(self, *sessions):
		"""Log a PreCompact row for each session."""
		write_rows(self.log, *[{'event': 'pre', 'session_id': sid, 'ts': 1} for sid in sessions])

	def test_context_tune_history(self):
		"""Each kind has its own count and newest times; unknown only when there is one; older entries are classified and saved."""
		self.assertEqual(self.history()[0], 'compaction history: no compaction recorded')
		path = self.project_transcript('first', 'master-id', boundary(1), summary(1, ASKED), boundary(2), summary(2, ASKED),
		                               boundary(3, 'auto'))
		self.pre('master-id', 'master-id', '', 5, 'gone-id')
		write_rows(self.log, {'event': 'pre', 'ts': 4})
		lines = self.history()
		self.assertEqual(lines[:4], ['compaction history: 3 compaction(s) of the sessions in %s' % self.log,
		                             '  auto    1: 2026-12-14T12:03', '  self    2: 2026-12-14T12:02, 2026-12-14T12:01',
		                             '  manual  0'])
		self.assertTrue(lines[4].startswith('context-tune history:'), lines)
		self.assertEqual([(r['provider'], r['kind']) for r in self.logged() if r['event'] == 'history'],
		                 [('claude', 'self'), ('claude', 'self'), ('claude', 'auto')])
		self.assertEqual(self.history('1')[2], '  self    2: 2026-12-14T12:02')
		write_rows(path, boundary(4))
		self.assertEqual(self.history()[4], '  unknown 1: 2026-12-14T12:04')
		self.assertEqual(self.history('--json'), [])

	def test_history_of_a_boundary_without_time(self):
		"""A boundary without a timestamp is counted and shown as "?"."""
		row = boundary(1, 'auto')
		del row['timestamp']
		self.project_transcript('first', 'master-id', row)
		self.pre('master-id')
		self.assertEqual(self.history()[1], '  auto    1: ?')

	def test_history_reads_every_registered_project(self):
		"""A session of another registered project is classified and saved."""
		self.project_transcript('second', 'other-id', boundary(1), summary(1, ASKED))
		self.pre('other-id')
		self.assertEqual(self.history()[0], 'compaction history: no compaction recorded')
		lines = self.history(folders={'home': self.folder / 'first', 'b': self.folder / 'second'})
		self.assertEqual(lines[2], '  self    1: 2026-12-14T12:01')
		self.assertEqual([r['kind'] for r in self.logged() if r['event'] == 'history'], ['self'])

	def test_transcript_lookup_stays_in_the_project(self):
		"""A logged id with a path separator, or a transcript of another working folder with the same name, is not the session's."""
		first, second = str(self.folder / 'first'), str(self.folder / 'second')
		claude_dir = lambda project: str(self.folder / 'claude' / Path(project).name)
		path = self.project_transcript('first', 'own-id', {'type': 'user', 'cwd': first})
		self.project_transcript('second', 'x', {'type': 'user'})
		with mock.patch.dict(os.environ), mock.patch.object(self.claude, 'transcript_dir', side_effect=claude_dir):
			del os.environ['CLAUDE_TRANSCRIPTS_DIR']
			self.assertEqual(self.claude.compaction_transcript((first,), 'own-id'), str(path))
			self.assertIsNone(self.claude.compaction_transcript((first,), os.path.join('..', 'second', 'x')))
			self.project_transcript('first', 'foreign-id', {'type': 'user', 'cwd': second})
			self.assertIsNone(self.claude.compaction_transcript((first,), 'foreign-id'))

	def test_history_finds_a_codex_rollout_of_another_project(self):
		"""The rollout of a session of the second registered project is read."""
		rollout = self.folder / 'codex' / 'rollout-rolled-4.jsonl'
		rollout.parent.mkdir()
		write_rows(rollout, {'type': 'session_meta', 'payload': {'cwd': str(self.folder / 'second')}},
		           {'type': 'compacted', 'payload': {}, 'timestamp': stamp(8)})
		self.pre('rolled-4')
		lines = self.history(folders={'home': self.folder / 'first', 'b': self.folder / 'second'})
		self.assertEqual(lines[4], '  unknown 1: 2026-12-14T12:08')

	def test_history_owner_is_the_saved_row_not_a_hook_row(self):
		"""The PreCompact row before a saved entry names no provider."""
		self.pre('codex-9')
		write_rows(self.log, dict(self.claude._compaction_detail(stamp(5)), event='history', provider='gpt', session_id='codex-9', kind='self'))
		self.assertEqual(self.history()[2], '  self    1: 2026-12-14T12:05')

	def test_history_reads_each_session_by_its_provider(self):
		"""Hook pairs without a transcript are never saved; a Codex rollout and saved rows stay with their provider."""
		pairs = [{'event': 'pre', 'session_id': 'codex-1', 'trigger': 'auto', 'ts': 10}, {'event': 'post', 'session_id': 'codex-1', 'ts': 11}]
		write_rows(self.log, *pairs)
		self.assertEqual(self.history()[1], '  auto    1: 1970-01-01T00:00')
		self.assertEqual(self.logged(), pairs)
		saved = dict(self.claude._compaction_detail(stamp(5)), event='history', provider='gpt', session_id='codex-2', kind='self')
		write_rows(self.log, saved)
		self.assertEqual(self.history()[2], '  self    1: 2026-12-14T12:05')
		self.assertEqual(self.logged(), pairs + [saved])
		rollout = self.folder / 'codex' / 'rollout-rolled-3.jsonl'
		rollout.parent.mkdir()
		write_rows(rollout, {'type': 'session_meta', 'payload': {'cwd': str(self.folder / 'first')}},
		           {'type': 'compacted', 'payload': {}, 'timestamp': stamp(7)})
		self.pre('rolled-3')
		self.project_transcript('first', 'master-id', boundary(9, 'auto'))
		self.pre('master-id')
		self.assertEqual(self.history()[4], '  unknown 1: 2026-12-14T12:07')
		for name in ('gpt', 'codex'):
			lines = self.history('--provider', name)
			self.assertEqual(lines[0], 'compaction history: 2 compaction(s) of the sessions in %s' % self.log)
			self.assertEqual(lines[1:3], ['  auto    0', '  self    1: 2026-12-14T12:05'])
			self.assertEqual(lines[4], '  unknown 1: 2026-12-14T12:07')
		self.assertEqual(self.history('--provider', 'claude')[:2],
		                 ['compaction history: 1 compaction(s) of the sessions in %s' % self.log, '  auto    1: 2026-12-14T12:09'])
		self.assertEqual(self.history('--provider', 'nobody')[0], 'compaction history: no compaction recorded')


if __name__ == '__main__':
	unittest.main()
