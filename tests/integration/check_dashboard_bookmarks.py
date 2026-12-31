"""Bookmark stars and the "Bookmarks only" switch of the dashboard: the page's own functions and template expressions under Node, without a browser.

Python reads the elements of index.html. The Node script loads app.js into one context per page, expands the x-for and x-if templates around
an element, evaluates its bindings and runs its event handlers against a fake server. Skips without Node."""
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import itlib  # noqa: E402

ASSETS = Path(itlib.KIT) / "assets" / "v2"
VOID = set("area base br col embed hr img input link meta source track wbr".split())

SCRIPT = r"""
const vm = require('vm'), fs = require('fs');
const { source, nodes } = JSON.parse(fs.readFileSync(0, 'utf8'));
const later = [];

// ---- one page: the component of app.js with a fake server and the elements of index.html ----
function openPage(tasks) {
  const page = { calls: [], reply: null, parts: {}, read: null, late: null };	// read: data of a GET as the server has it when asked; late: a promise that holds the answer back
  const ctx = {
    console, performance, setTimeout: (f, ms) => { later.push(setTimeout(f, ms)); return later.at(-1); }, clearTimeout, setInterval() {}, addEventListener() {},
    URLSearchParams, URL, TextEncoder, AbortController, crypto: globalThis.crypto, MutationObserver: class { observe() {} },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} }, location: { hash: '', reload() {} }, navigator: {},
    document: { hidden: false, activeElement: null, documentElement: { dataset: { bsTheme: 'dark' } },
                querySelector: () => null, getElementById: () => null, addEventListener: (name, f) => { if (name === 'alpine:init') page.init = f; } },
    Alpine: { data: (name, f) => { page.parts[name] = f; }, raw: x => x },
    async fetch(url, init) {
      if (init.method === 'GET') {
        const data = JSON.parse(JSON.stringify(page.read(url)));
        await page.late;
        return { ok: true, status: 200, json: async () => ({ ok: true, data }) };
      }
      page.calls.push([init.method, url, JSON.parse(init.body)]);
      const fail = page.reply;
      return { ok: !fail, status: fail ? 503 : 200, json: async () => fail ? { ok: false, error: { code: 'busy', message: fail } } : { ok: true, data: JSON.parse(init.body) } };
    },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(source, ctx);
  page.init();
  const app = page.app = page.parts.dash();
  Object.assign(app, { schedule() {}, async refresh() {}, $nextTick() {}, goTo() {}, openModal(kind, fields) { app.modal = { kind, error: '', ...fields }; } });
  app.meta = { project: 'Alpha', project_name: 'Alpha', project_folder: 'alpha', project_key: 'k', refresh_seconds: 0 };
  app.applyLayout({});
  app.panels = { tasks: { data: tasks }, questions: { data: { open: [], other: [] } } };
  const compile = (code) => vm.runInContext('(function (app, scope) { with (app) { with (scope) { ' + code + ' } } })', ctx);
  const value = (code, scope) => compile('return (' + code + ');')(app, scope);

  // The variables of every rendering of NODE: the templates around it are expanded, a false x-if renders nothing.
  function renderings(node) {
    const a = node.attrs, outer = node.parent == null ? [{}] : renderings(nodes[node.parent]);
    if (a['x-for']) {
      const [, name, list] = a['x-for'].match(/^(\w+) in ([^]+)$/);
      return outer.flatMap(scope => Array.from(value(list, scope), item => ({ ...scope, [name]: item })));
    }
    if (a['x-if']) return outer.filter(scope => value(a['x-if'], scope));
    return a['x-data'] && a['x-data'] !== 'dash' ? outer.map(scope => ({ ...scope, ...value(a['x-data'], scope) })) : outer;
  }
  function shown(node, scope) {
    return (node.attrs['x-show'] == null || !!value(node.attrs['x-show'], scope)) && (node.parent == null || shown(nodes[node.parent], scope));
  }
  // The rendered elements of the only node with all the attribute texts in WANTED, with their bindings evaluated.
  page.all = (wanted) => {
    const found = nodes.filter(n => Object.entries(wanted).every(([key, text]) => key === 'under' ? ancestors(n).some(p => JSON.stringify(p.attrs).includes(text))
      : key === 'label' ? n.label === text : (n.attrs[key] || '').includes(text)));
    if (found.length !== 1) throw new Error(found.length + ' elements for ' + JSON.stringify(wanted));
    const node = found[0], a = node.attrs, bound = (name, scope) => a[':' + name] ? value(a[':' + name], scope) : a[name];
    return renderings(node).map(scope => ({
      scope, text: a['x-text'] ? value(a['x-text'], scope) : '', shown: shown(node, scope), set: !!a[':class'] && String(value(a[':class'], scope)),
      disabled: !!bound('disabled', scope), pressed: bound('aria-pressed', scope), checked: !!bound('checked', scope), open: !!bound('open', scope),
      title: bound('title', scope), label: bound('aria-label', scope),
      fire: (name, target) => compile(a['@' + name].startsWith('if ') ? a['@' + name] : 'return ' + a['@' + name])(app, { ...scope, $event: { target } }),
    }));
  };
  page.one = (wanted) => { const got = page.all(wanted); if (got.length !== 1) throw new Error(got.length + ' renderings of ' + JSON.stringify(wanted)); return got[0]; };
  return page;
}
function ancestors(n) { return n.parent == null ? [] : [nodes[n.parent], ...ancestors(nodes[n.parent])]; }

const OPEN_STAR = { '@click': 'toggleTaskBookmark(t)', under: 'tasksShown()' }, DONE_STAR = { '@click': 'toggleTaskBookmark(t)', under: 'recentOpen()' };
const DIALOG_STAR = { '@click': 'toggleTaskBookmark(modal.task)' }, QUESTION_STAR = { '@click': 'toggleQuestionBookmark(modal.question)' };
const SWITCH = { label: 'Bookmarks only', under: 'task-filter' }, OPEN_ONLY = { label: 'Show non-closed only', under: 'task-filter' }, GROUPS = { 'x-text': 'n()[g.id]' }, REVIEW = { 'x-show': "taskFilter() === 'review'" };
const EMPTY = { 'x-show': '!tasksShown().length' }, HIDDEN = { 'x-show': 'tasksHiddenText()' }, DONE = { ':open': 'recentOpen()' }, DONE_TITLE = { 'x-text': 'countTitle(onlyTaskBookmarks()' };

const task = (id, more) => ({ id, title: 'Task ' + id, state: 'idle', project: 'Alpha', bookmarked: false, can_bookmark: true, ...more });
const marked = (id, more) => task(id, { bookmarked: true, ...more });
const done = [task(10, { state: 'done' }), ...[11, 12, 13, 14, 15, 16, 17].map(n => marked(n, { state: 'done' })), marked(9, { state: 'done', beyond_recent: true, archived: true })];
const data = (open, recent_done) => JSON.parse(JSON.stringify({ open, recent_done }));
const fresh = () => openPage(data([task(1), marked(2, { state: 'paused' }), marked(3, { state: 'review' }), task(4, { state: 'review' }), marked(5, { state: 'prerelease', project: 'Beta' })], done));
const ids = rows => rows.map(r => r.scope.t.id);
let failed = 0;
function check(name, got, want) {
  const same = JSON.stringify(got) === JSON.stringify(want);
  if (!same) failed++;
  console.log((same ? 'PASS ' : 'FAIL ') + name + (same ? '' : ' | got ' + JSON.stringify(got) + ', expected ' + JSON.stringify(want)));
}
const flip = (page, on) => page.one(SWITCH).fire('change', { checked: on });

async function main() {
  // The stars follow the bookmark of their row.
  let p = fresh();
  p.app.modal = { kind: 'task', error: '', task: marked(3) };
  const looks = star => [star.scope.t ? star.scope.t.id : 'dialog', star.text, star.set, star.pressed, star.title, star.label, star.shown, star.disabled];
  check('open rows show their star', p.all(OPEN_STAR).map(looks), [
    [1, '☆', 'false', false, 'Add bookmark', 'Bookmark T1', true, false],
    [3, '★', 'is-set', true, 'Remove bookmark', 'Bookmark T3', true, false],
    [4, '☆', 'false', false, 'Add bookmark', 'Bookmark T4', true, false]]);
  check('completed rows show their star', p.all(DONE_STAR).slice(0, 2).map(looks), [
    [10, '☆', 'false', false, 'Add bookmark', 'Bookmark T10', true, false],
    [11, '★', 'is-set', true, 'Remove bookmark', 'Bookmark T11', true, false]]);
  const dialog = () => looks(p.one(DIALOG_STAR));
  check('the task dialog shows a set star', dialog(), ['dialog', '★', 'is-set', true, 'Remove bookmark', 'Bookmark T3', true, false]);
  p.app.modal.task = task(1);
  check('the task dialog shows an empty star', dialog(), ['dialog', '☆', 'false', false, 'Add bookmark', 'Bookmark T1', true, false]);
  p.app.modal.task = task(1, { can_bookmark: false });
  check('no star without can_bookmark', p.one(DIALOG_STAR).shown, false);

  // The switch: every bookmarked task whatever its state and age.
  p = fresh();
  const view = () => ({ on: p.one(SWITCH).checked, open: ids(p.all(OPEN_STAR)), done: ids(p.all(DONE_STAR)), title: p.one(DONE_TITLE).text, hidden: p.all(HIDDEN)[0].shown,
                        locked: p.all(GROUPS).every(b => b.disabled), group: p.all(GROUPS).filter(b => b.pressed && b.set === 'active').map(b => b.text) });
  const off = { on: false, open: [1, 3, 4], done: [10, 11, 12, 13, 14], title: 'Recently completed (5 of 8)', hidden: true, locked: false, group: ['Active (3)'] };
  check('switch off: the saved group and the recent completed tasks', view(), off);
  flip(p, true);
  check('switch on: every bookmarked task', view(), { on: true, open: [2, 3, 5], done: [11, 12, 13, 14, 15, 16, 17, 9], title: 'Completed (8)', hidden: false, locked: true, group: ['All (3)'] });
  p.calls.length = 0;
  await p.app.flushView();
  check('the switch is saved with the view', p.calls.map(c => [c[0], c[1], c[2].layout.opts]), [['PATCH', '/api/v2/view-settings', { tasks: { onlyBookmarks: true } }]]);
  p.app.setOpt('tasks', 'showRecent', false);
  p.app.setOpt('tasks', 'recentOpen', false);
  check('switch on: completed bookmarks stay unfolded', [p.one(DONE).shown, p.one(DONE).open], [true, true]);
  p.one(DONE).fire('toggle', { open: true });
  check('switch on: folding keeps the saved choice', p.app.opt('tasks', 'recentOpen'), false);
  check('switch on: "Show non-closed only" is locked', p.one(OPEN_ONLY).disabled, true);
  flip(p, false);
  check('switch off: the saved choices return', [p.one(DONE).shown, p.one(DONE).open, p.one(SWITCH).checked, ids(p.all(OPEN_STAR))], [false, false, false, [1, 3, 4]]);
  check('switch off: "Show non-closed only" has its saved value and works again', [p.one(OPEN_ONLY).disabled, p.one(OPEN_ONLY).checked], [false, true]);
  p.one(OPEN_ONLY).fire('change', { checked: false });
  check('"Show non-closed only" off: the completed tasks are back', [p.one(OPEN_ONLY).checked, p.one(DONE).shown], [false, true]);
  p.app.setOpt('tasks', 'recentOpen', true);
  p.one(DONE).fire('toggle', { open: false });
  check('switch off: folding is saved', [p.app.opt('tasks', 'recentOpen'), p.one(DONE).open], [false, false]);
  p.app.setOpt('tasks', 'recentLimit', 3);
  p.app.setOpt('tasks', 'limit', 2);
  check('switch off: the saved number of completed tasks', [ids(p.all(DONE_STAR)), p.one(DONE_TITLE).text], [[10, 11, 12], 'Recently completed (3 of 8)']);

  // Filters and counters together with the switch.
  p = fresh();
  p.app.tasksReview = true;
  check('review counter alone', [ids(p.all(OPEN_STAR)), p.one(REVIEW).shown], [[3, 4], true]);
  flip(p, true);
  check('review counter with the switch', [ids(p.all(OPEN_STAR)), p.one(REVIEW).shown, p.one(REVIEW).text], [[3], true, 'In review (1) ×']);
  p.app.goToTasks('active');
  check('an overview counter leads to all its tasks', [p.one(SWITCH).checked, ids(p.all(OPEN_STAR))], [false, [1, 3, 4]]);
  p = fresh();
  flip(p, true);
  p.app.goToTasks('review');
  check('the review counter leads to all its tasks', [p.one(SWITCH).checked, ids(p.all(OPEN_STAR))], [false, [3, 4]]);
  p = openPage(data([marked(1, { only_provider: 'one' }), marked(2, { only_provider: 'two' }), marked(3), task(4, { only_provider: 'one' })], []));
  flip(p, true);
  p.app.setOpt('tasks', 'onlyProvider', 'one');
  check('provider filter with the switch', ids(p.all(OPEN_STAR)), [1]);
  p = fresh();
  flip(p, true);
  const search = text => { p.app.taskQuery = text; return [p.all(EMPTY)[0].shown && p.one(EMPTY).text, ids(p.all(OPEN_STAR)), ids(p.all(DONE_STAR))]; };
  check('text filter finds an open bookmark', search('T5'), [false, [5], []]);
  check('text filter finds a completed bookmark only', search('T9'), ['No matching open tasks.', [], [9]]);
  check('text filter without a match', search('zzz'), ['No matching tasks.', [], []]);
  p.app.taskQuery = '';
  p.app.setOpt('tasks', 'project', 'Beta');
  check('project filter with a match', [ids(p.all(OPEN_STAR)), ids(p.all(DONE_STAR))], [[5], []]);
  p.app.setOpt('tasks', 'project', 'Gamma');
  check('project filter without a match', [p.one(EMPTY).shown, p.one(EMPTY).text], [true, 'No matching tasks.']);
  const empty = (open, closed, on, query = '') => { const q = openPage(data(open, closed)); if (on) flip(q, true); q.app.taskQuery = query; return [q.one(EMPTY).shown, q.one(EMPTY).text]; };
  check('bookmarks on completed tasks only', empty([task(1)], done, true), [true, 'No bookmarked open tasks.']);
  check('completed bookmarks hidden by the filter', empty([task(1)], done, true, 'zzz'), [true, 'No matching tasks.']);
  check('open bookmarks only, hidden by the filter', empty([marked(1)], [task(10)], true, 'zzz'), [true, 'No matching tasks.']);
  check('no bookmark at all', empty([task(1)], [task(10)], true), [true, 'No bookmarked tasks.']);
  check('no bookmark at all with a filter', empty([task(1)], [task(10)], true, 'zzz'), [true, 'No bookmarked tasks.']);
  check('switch off: no open task', empty([], done, false), [true, 'No open tasks.']);
  check('switch off: nothing matches', empty([task(1)], done, false, 'zzz'), [true, 'No matching tasks.']);
  check('switch off: nothing in the group', empty([marked(2, { state: 'paused' })], [], false), [true, 'No tasks in this view.']);
  p = openPage(null);
  check('no text before the first data', p.one(EMPTY).text, '');

  // Saving: the lists and the open dialog follow the saved value only.
  p = fresh();
  p.app.modal = { kind: 'task', error: '', task: task(1) };
  const stars = n => [p.app.d('tasks').open.concat(p.app.d('tasks').recent_done).find(t => t.id === n).bookmarked, p.app.modal.task?.id === n && p.app.modal.task.bookmarked];
  const click = async (star) => { p.calls.length = 0; await star.fire('click'); return p.calls; };
  check('dialog star: request', await click(p.one(DIALOG_STAR)), [['PATCH', '/api/v2/tasks/1/bookmark', { bookmarked: true }]]);
  check('dialog star: list and dialog are set', [stars(1), p.app.toasts.at(-1).text], [[true, true], 'Bookmark added']);
  check('row star: request', await click(p.all(OPEN_STAR)[0]), [['PATCH', '/api/v2/tasks/1/bookmark', { bookmarked: false }]]);
  check('row star: list and dialog are cleared', [stars(1), p.app.toasts.at(-1).text], [[false, false], 'Bookmark removed']);
  check('completed row star: request', await click(p.all(DONE_STAR)[1]), [['PATCH', '/api/v2/tasks/11/bookmark', { bookmarked: false }]]);
  check('completed row star: only this row changes', [stars(11), stars(12), stars(1)], [[false, false], [true, false], [false, false]]);
  await click(p.all(DONE_STAR)[0]);
  check('completed row star: the dialog of another task stays', [stars(10), p.one(DIALOG_STAR).text], [[true, false], '☆']);
  await click(p.all(DONE_STAR)[0]);
  p.app.modal = { kind: 'task', error: '', task: marked(12) };
  await click(p.one(DIALOG_STAR));
  check('dialog star of a completed task: its row follows', [stars(12), p.all(DONE_STAR).map(s => s.text)], [[false, false], ['☆', '☆', '☆', '★', '★']]);
  p.app.modal.task = task(1);
  p.reply = 'T1 not saved. The writer is busy. Try again shortly.';
  const shown = 'Saving failed after 3 tries: ' + p.reply;
  await click(p.all(OPEN_STAR)[0]);
  check('failed save: nothing changes, the dialog shows why', [stars(1), p.app.modal.error, p.app.busy], [[false, false], shown, false]);
  p.app.modal = { kind: null };
  await click(p.all(OPEN_STAR)[0]);
  check('failed save without a dialog: a message stays', [stars(1)[0], p.app.toasts.at(-1).kind, p.app.toasts.at(-1).text], [false, 'danger', shown]);
  p.reply = null;
  p.app.busy = true;
  check('no second save while one runs', [await click(p.all(OPEN_STAR)[0]), p.all(OPEN_STAR)[0].disabled, p.all(DONE_STAR)[0].disabled], [[], true, true]);
  p.app.modal = { kind: 'task', error: '', task: task(1) };
  check('task dialog: no second save while one runs', p.one(DIALOG_STAR).disabled, true);
  p.app.modal = { kind: 'question', error: '', question: { id: 7, bookmarked: false, can_bookmark: true } };
  check('question dialog: no second save while one runs', p.one(QUESTION_STAR).disabled, true);
  p.app.busy = false;
  p.app.d('tasks').open[0].can_bookmark = false;
  check('no save without can_bookmark', await click(p.all(OPEN_STAR)[0]), []);
  p = openPage(null);
  p.app.modal = { kind: 'task', error: '', task: task(1) };
  await click(p.one(DIALOG_STAR));
  check('dialog star without the data of the Tasks panel', p.one(DIALOG_STAR).text, '★');

  // Two open pages: a page with older data asks for the value it offers, so it never undoes the bookmark of the other page.
  p = fresh();
  const other = fresh();
  await click(p.all(OPEN_STAR)[0]);
  await other.all(OPEN_STAR)[0].fire('click');
  check('a second page keeps the bookmark', [other.calls[0][2], other.all(OPEN_STAR)[0].text], [{ bookmarked: true }, '★']);

  // New task data from a poll: the star of the open dialog follows its row.
  let version = 0;
  const poll = (rows, completed, query = '') => {
    p.read = () => ({ generated_at: 'now', panels: { tasks: rows ? { version: 'v' + ++version, data: data(rows, completed) } : { unchanged: true, version: 'v' + version } } });
    return p.app.loadBatch(['tasks'], [], p.app.seq, query, 1000, version, {});
  };
  const pair = () => [p.all(OPEN_STAR).concat(p.all(DONE_STAR)).filter(s => s.scope.t.id === p.app.modal.task.id).map(s => s.text), p.one(DIALOG_STAR).text];
  p = fresh();
  p.app.modal = { kind: 'task', error: '', task: task(1) };
  check('poll: the data is taken', await poll([marked(1)], done), true);
  check('poll: a star set on another page', pair(), [['★'], '★']);
  check('poll: the next click removes it', (await click(p.one(DIALOG_STAR)))[0][2], { bookmarked: false });
  p.app.modal.task = marked(1);
  await poll([task(1)], done);
  check('poll: a star removed on another page', pair(), [['☆'], '☆']);
  p.app.modal.task = marked(1);
  await poll();
  check('poll without news: a dialog with an older answer is corrected', pair(), [['☆'], '☆']);
  p.app.modal.task = task(11, { state: 'done' });
  await poll([task(1)], done);
  check('poll: the star of a completed task', pair(), [['★'], '★']);
  p.app.modal.task = marked(9, { state: 'done' });
  await poll([task(1)], []);
  check('poll: an old task that left the list has no bookmark any more', pair(), [[], '☆']);
  p.app.meta.projects = { Alpha: {}, Beta: {} };
  p.app.setOpt('tasks', 'project', 'Beta');
  p.app.modal.task = marked(1);
  await poll([marked(1), task(5, { project: 'Beta' })], [], p.app.projectParam('tasks'));
  check('a project choice: the lists hold all projects, the task elsewhere keeps its star', [p.app.projectParam('tasks'), p.all(OPEN_STAR).length, p.one(DIALOG_STAR).text], ['', 1, '★']);
  await poll([task(1), task(5, { project: 'Beta' })], [], p.app.projectParam('tasks'));
  check('a project choice: a star removed elsewhere goes', p.one(DIALOG_STAR).text, '☆');
  p = fresh();
  check('poll without a dialog', await poll([task(1)], []), true);

  p = openPage(null);
  p.app.modal = { kind: 'task', error: '', task: marked(1) };
  p.read = () => ({ generated_at: 'now', panels: { tasks: { error: 'no data', version: 'error' }, sqlite: { version: 'v1', data: {} } } });
  check('poll without task data: the star stays', [await p.app.loadBatch(['tasks'], [], p.app.seq, '', 1000, 1, {}), p.one(DIALOG_STAR).text], [false, '★']);
  p.read = () => ({ generated_at: 'now', panels: { sqlite: { version: 'v1', data: {} } } });
  check('poll of another panel: the star stays', [await p.app.loadBatch(['sqlite'], [], p.app.seq, '', 1000, 2, {}), p.one(DIALOG_STAR).text], [true, '★']);

  // An answer for the dialog that was read before a save and arrives after it.
  for (const on of [true, false]) {
    const word = on ? 'set' : 'removed', want = on ? '★' : '☆';
    const slow = () => {
      p = openPage(data([task(1, { bookmarked: !on }), task(2)], []));
      const dialogTask = task(1, { bookmarked: !on });
      p.read = () => ({ ...dialogTask, history: [] });
      let open;
      p.late = new Promise(done => { open = done; });
      return open;
    };
    let answer = slow();
    p.app.modal = { kind: 'task', error: '', loadingHistory: false, task: task(1, { bookmarked: !on }) };
    const history = p.app.loadTaskHistory();
    await p.one(DIALOG_STAR).fire('click');
    answer();
    await history;
    check('star ' + word + ' while the History loads', [!!p.app.modal.task.history, pair()], [true, [[want], want]]);
    answer = slow();
    const opening = p.app.openTask(1);
    await p.all(OPEN_STAR)[0].fire('click');
    answer();
    await opening;
    check('star ' + word + ' while the dialog opens', [p.app.modal.kind, pair()], ['task', [[want], want]]);
    p.read = () => task(1, { bookmarked: !on });
    await p.app.openTask(1);
    check('a dialog opened after the save (' + word + ') shows what the server has', p.one(DIALOG_STAR).text, on ? '☆' : '★');
  }
  p = fresh();

  // The question dialog has the star of the Questions panel.
  p.app.modal = { kind: 'question', error: '', question: { id: 7, bookmarked: true, can_bookmark: true } };
  let star = p.one(QUESTION_STAR);
  check('question dialog: set star', [star.text, star.set, star.pressed, star.title, star.label], ['★', 'is-set', true, 'Remove bookmark', 'Bookmark Q7']);
  check('question dialog: request', await click(star), [['PATCH', '/api/v2/questions/7/bookmark', { bookmarked: false }]]);
  star = p.one(QUESTION_STAR);
  check('question dialog: empty star', [star.text, star.set, star.pressed, star.title], ['☆', 'false', false, 'Add bookmark']);
}
main().catch(e => { failed++; console.log('FAIL the script stopped | ' + e.stack); }).finally(() => { later.forEach(clearTimeout); process.exitCode = failed ? 1 : 0; });
"""


class Page(HTMLParser):
	"""The elements of the page in order: attributes, number of the parent element and, for an input, the text of its label."""

	def __init__(self):
		"""Start with an empty page."""
		super().__init__()
		self.nodes, self.path = [], []

	def handle_starttag(self, tag, attrs):
		"""Add one element."""
		self.nodes.append(dict(tag=tag, attrs={k: v if v is not None else "" for k, v in attrs}, parent=self.path[-1] if self.path else None, label=""))
		if tag not in VOID:
			self.path.append(len(self.nodes) - 1)

	def handle_endtag(self, tag):
		"""Close the innermost element; the page closes every element it opens."""
		if tag not in VOID:
			assert self.nodes[self.path[-1]]["tag"] == tag, "line %d: </%s> closes <%s>" % (self.getpos()[0], tag, self.nodes[self.path[-1]]["tag"])
			self.path.pop()

	def handle_data(self, data):
		"""Give the inputs of a label its text."""
		label = next((i for i in self.path if self.nodes[i]["tag"] == "label"), None)
		if label is not None:
			for node in self.nodes[label:]:
				if node["tag"] == "input":
					node["label"] += data.strip()


def check_bookmarks():
	"""Stars, switch, filters, empty texts, saves, failed saves and two open pages."""
	node = shutil.which("node")
	if not node:
		raise itlib.Skip("node not installed")
	page = Page()
	page.feed((ASSETS / "index.html").read_text(encoding="utf-8"))
	data = json.dumps(dict(nodes=page.nodes, source=(ASSETS / "app.js").read_text(encoding="utf-8")))
	r = subprocess.run([node, "-e", SCRIPT], input=data.encode("utf-8"), capture_output=True, timeout=250)
	rows = r.stdout.decode("utf-8", "replace").splitlines()
	bad = [row for row in rows if not row.startswith("PASS ")]
	assert rows and not bad and not r.returncode, "; ".join(bad) or "no result: " + r.stderr.decode("utf-8", "replace")[-400:]
	return "%d checks of the page under node" % len(rows)


CHECKS = [("dashboard_bookmarks", itlib.wrap(check_bookmarks))]
