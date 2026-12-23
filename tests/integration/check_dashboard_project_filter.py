"""Headless Chrome checks of the project filter of the Tasks and Questions panels: a choice is applied to the loaded rows.

Invented data with a home project and two others; one question has no project. Checks skip without Node, Chrome or the CDN libraries."""
import atexit
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dash_lib as D  # noqa: E402
sys.path.insert(0, os.path.join(D.ROOT, "tests"))

SCRIPT = r"""
import { spawn } from 'node:child_process';
import { existsSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const url = process.argv[2];
const chromePath = ['/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', '/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser'].find(existsSync);
if (!chromePath) { console.log('NOCHROME'); process.exit(3); }
const profile = mkdtempSync(join(tmpdir(), 'smk-filter-'));
const chrome = spawn(chromePath, ['--headless=new', '--use-mock-keychain', '--password-store=basic', '--remote-debugging-port=0', `--user-data-dir=${profile}`,
  '--no-first-run', '--disable-background-networking', '--disable-gpu', 'about:blank'], { detached: true });
function endChrome() {
  try { process.kill(-chrome.pid, 'SIGKILL'); } catch (_) {}
  try { rmSync(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 }); } catch (_) {}
}
process.on('exit', endChrome);
for (const sig of ['SIGTERM', 'SIGINT', 'SIGHUP']) process.on(sig, () => process.exit(1));
setTimeout(() => process.exit(1), 240000).unref();
const sleep = ms => new Promise(r => setTimeout(r, ms));
const port = await new Promise(resolve => chrome.stderr.on('data', d => { const m = /ws:\/\/127\.0\.0\.1:(\d+)\//.exec(d); if (m) resolve(m[1]); }));
const tabs = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
const ws = new WebSocket(tabs.find(t => t.type === 'page').webSocketDebuggerUrl);
await new Promise(r => ws.onopen = r);
let seq = 0; const pending = new Map(); const errors = []; let requests = [];
ws.onmessage = e => {
  const m = JSON.parse(e.data);
  if (m.method === 'Runtime.exceptionThrown') errors.push(m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text);
  if (m.method === 'Network.requestWillBeSent' && m.params.request.url.includes('/api/v2/'))
    requests.push(m.params.request.method + ' ' + decodeURIComponent(m.params.request.url.split('/api/v2')[1]));
  if (m.id) pending.get(m.id)(m.result);
};
const send = (method, params = {}) => new Promise(r => { pending.set(++seq, r); ws.send(JSON.stringify({ id: seq, method, params })); });
async function js(expr) {
  const r = await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
  return r.result.value;
}
const check = (name, ok, detail = '') => console.log(`${ok ? 'PASS' : 'FAIL'} ${name} | ${(typeof detail === 'string' ? detail : JSON.stringify(detail)).replace(/(\\n| )+/g, ' ').slice(0, 300)}`);
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const VIEW = `Alpine.$data(document.querySelector('[x-data]'))`;
const QSEL = '[data-panel="questions"] .project-select', TSEL = '[data-panel="tasks"] .project-select', GSEL = 'select[aria-label="Project for all panels"]';
const pick = (sel, value) => js(`(() => { const s = document.querySelector('${sel}'); s.value = ${JSON.stringify(value)}; s.dispatchEvent(new Event('change', { bubbles: true })); })()`);
const state = () => js(`(() => { const q = document.querySelector('[data-panel="questions"]'), t = document.querySelector('[data-panel="tasks"]');
  const seen = (el, s) => [...el.querySelectorAll(s)].filter(e => e.offsetParent).map(e => e.textContent.trim());
  return { questions: seen(q, '.question-row a.fw-bold').map(x => x.replace(/^Q\\d+ /, '')).sort(), qhead: q.querySelector('h3').textContent,
    tasks: seen(t, '.list-group-item').join(' '), thead: t.querySelector('h3 span').textContent,
    badges: [...t.querySelectorAll('h3 .badge')].map(e => e.textContent), tsel: t.querySelector('.project-select').value }; })()`);
const panelReads = () => requests.filter(r => r.startsWith('GET /panels'));
const forProject = () => panelReads().filter(r => r.includes('project=') && /ids=[^&]*(questions|tasks)/.test(r));
async function waitFor(expr, ms) { for (let t = 0; t < ms; t += 200) { if (await js(expr)) return true; await sleep(200); } return false; }
const READY = `!!window.Alpine && !!${VIEW}.d('tasks') && !!${VIEW}.d('questions') && !!${VIEW}.d('context')`;
async function open() {
  await send('Page.navigate', { url });
  await sleep(500);
  return waitFor(READY, 30000);
}

await send('Runtime.enable'); await send('Page.enable'); await send('Network.enable');
await send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });
if (!await open()) { console.log('NOCDN the page did not load'); process.exit(3); }
await js(`${VIEW}.layout.refresh = 0, ${VIEW}.saveLayout(), ${VIEW}.showAllTasks()`);
await sleep(2500);
await js(`(async () => { const v = ${VIEW}; await v.toggleQuestionBookmark(v.d('questions').open.find(q => q.title === 'alpha open')); })()`);
await sleep(1500);
const all = await state();
check('all projects shown first', all.questions.length === 5 && all.questions.includes('no project'), all);

// From here on every panel read fails: what shows now can only come from the loaded rows.
await send('Network.setBlockedURLs', { urls: ['*/api/v2/panels*', '*/api/v2/questions/search*'] });
await js(`(() => { const t = (${VIEW}.loaded || ${VIEW}.d).call(${VIEW}, 'tasks'); t.open.find(x => x.title === 'alpha review').state = 'review'; t.in_review = 1; })()`);
const expected = { 'Alpha Game': ['alpha done', 'alpha open', 'no project'], 'Beta Search': ['beta open', 'no project'], 'Home Kit': ['home open', 'no project'], '': all.questions };
for (const name of ['Alpha Game', 'Beta Search', 'Home Kit', '']) {
  requests = []; await pick(QSEL, name); await sleep(700);
  const s = await state();
  check('questions filter ' + (name || 'All'), same(s.questions, expected[name]) && s.qhead === 'Questions · ' + expected[name].length, s);
  check('questions choice sends no panel request ' + (name || 'All'), !panelReads().length && requests.some(r => r.startsWith('PATCH /view-settings')), requests);
}
for (const [name, rows] of [['Alpha Game', ['alpha task', 'alpha review']], ['Beta Search', ['beta task']], ['', null]]) {
  requests = []; await pick(TSEL, name); await sleep(700);
  const s = await state();
  const open_ = rows ? rows.length : null;
  check('tasks filter ' + (name || 'All'), rows ? rows.every(r => s.tasks.includes(r)) && !s.tasks.includes(name === 'Alpha Game' ? 'beta task' : 'alpha task')
    && s.thead === `Open tasks (${open_})` : s.thead === all.thead && s.tasks.includes('alpha task') && s.tasks.includes('beta task'), s);
  check('tasks numbers ' + (name || 'All'), s.badges[1] === 'In review: ' + (name === 'Beta Search' ? 0 : 1), s.badges);
  check('tasks choice sends no panel request ' + (name || 'All'), !panelReads().length, requests);
}
await pick(TSEL, 'Beta Search'); await sleep(300);
requests = []; await js(`${VIEW}.showAllTasks()`); await sleep(700);
check('show all tasks sends no panel request', !panelReads().length && (await state()).thead === all.thead, requests);

// Both choices together leave the other panel alone, and the overview numbers follow each panel's own choice.
await pick(TSEL, 'Beta Search'); await pick(QSEL, 'Alpha Game'); await sleep(700);
let over = await js(`(({ questions, blocked, inReview }) => ({ questions, blocked, inReview }))(${VIEW}.overview())`);
check('overview follows the panel choices', over.questions === 2 && over.inReview === 0, over);

// The same loaded data and choice give the same object; new data or another choice never shows old rows.
const cache = await js(`(() => { const v = ${VIEW}, was = v.panels.tasks, out = {};
  const titles = () => v.d('tasks').open.map(t => t.title);
  const first = v.d('tasks'); out.same = v.d('tasks') === first;
  v.setOpt('tasks', 'project', 'Alpha Game'); out.choice = titles();
  v.setOpt('tasks', 'project', 'Beta Search'); out.back = titles();
  v.panels.tasks = { ...was, data: { ...v.loaded('tasks'), open: v.loaded('tasks').open.map(t => ({ ...t, title: t.title + ' new' })) } }; out.fresh = titles();
  v.panels.tasks = was;
  const context = v.loaded('context'); v.layout.opts.context = { ...v.layout.opts.context, project: 'Alpha Game' };
  v.panels['context' + v.projectParam('context')] = { data: context }; out.other = v.d('context') === context;
  delete v.layout.opts.context.project; return out; })()`);
check('one result per loaded data and choice', cache.same && same(cache.choice.sort(), ['alpha review', 'alpha task']) && same(cache.back, ['beta task']) && same(cache.fresh, ['beta task new']), cache);
check('a panel without rows of projects gets its data as loaded', cache.other === true, cache);
await js(`(() => { const q = ${VIEW}.loaded('questions').other.find(x => x.title === 'alpha done'); q.was = [q.turn, q.read]; q.turn = 'answered'; q.read = false; })()`);
// The other fields of the loaded data stay under a choice.
const kept = await js(`(() => { const v = ${VIEW}, was = [v.panels.tasks, v.panels.questions];
  v.setOpt('tasks', 'project', 'Alpha Game'); v.setOpt('questions', 'project', 'Alpha Game');
  v.panels.tasks = { ...was[0], data: { ...v.loaded('tasks'), task_loop: { label: 'loop' }, verification: { label: 'checked' } } };
  v.panels.questions = { ...was[1], data: { ...v.loaded('questions'), preview_lines: 7 } };
  const t = v.d('tasks'), out = { loop: t.task_loop?.label, verification: t.verification?.label, lines: v.d('questions').preview_lines };
  [v.panels.tasks, v.panels.questions] = was; return out; })()`);
check('tasks keep their other fields under a choice', kept.loop === 'loop' && kept.verification === 'checked', kept);
check('questions keep their other fields under a choice', kept.lines === 7, kept);
await pick(QSEL, 'Beta Search'); await sleep(300);
const none = await js(`({ answers: ${VIEW}.overview().answers, rows: ${VIEW}.d('questions').other.length })`);
check('answers count only the chosen project', none.answers === 0, none);
await pick(QSEL, 'Alpha Game'); await sleep(300);
const some = await js(`${VIEW}.overview().answers`);
check('answers of the chosen project are counted', some === 1, String(some));
await js(`(() => { const q = ${VIEW}.loaded('questions').other.find(x => x.title === 'alpha done'); [q.turn, q.read] = q.was; })()`);

// A dialog can show a row of another project than the panel's choice.
const modal = await js(`(async () => { const v = ${VIEW};
  const task = (v.loaded || v.d).call(v, 'tasks').open.find(t => t.title === 'alpha task');
  const q = (v.loaded || v.d).call(v, 'questions').open.find(x => x.title === 'home open');
  return { task: !!v.taskRow(task.id), question: !!v.questionRow(q.id), other: !!v.questionRow((v.loaded || v.d).call(v, 'questions').other[0].id) }; })()`);
check('dialog finds rows of other projects', modal.task && modal.question && modal.other, modal);
const star = await js(`(() => { const v = ${VIEW}, task = { id: -1, bookmarked: true };
  v.refreshTaskStar.call({ modal: { task }, taskRow: () => undefined, projectParam: id => v.projectParam(id) }); return task.bookmarked; })()`);
check('a star without a listed row is cleared under a choice', star === false, String(star));
requests = [];
await js(`(async () => { const v = ${VIEW};
  await v.refreshQuestion.call({ modal: { kind: 'question', question: { id: 999, revision: 1 } }, questionRow: () => undefined, projectParam: id => v.projectParam(id) }); })()`);
check('an unlisted question without a star is not read again', !requests.some(r => r.includes('/questions/999')), requests);

// A search still asks the server for the chosen project.
requests = [];
await js(`(async () => { const v = ${VIEW}; v.openQuestionSearch(); v.modal.query = 'open'; await v.searchQuestions(); v.closeModal(); })()`);
check('search asks for the project', requests.some(r => r.startsWith('GET /questions/search?q=open&project=Alpha Game')), requests);
await send('Network.setBlockedURLs', { urls: [] });
await js(`(async () => { const v = ${VIEW}; v.openQuestionSearch(); v.modal.query = 'open'; await v.searchQuestions(); v.closeModal(); })()`);
await sleep(700);
let s = await state();
check('search results hold the filter', same(s.questions, ['alpha open']), s.questions);
await js(`${VIEW}.showSearchResults = false`);
await pick(QSEL, 'Beta Search'); await sleep(700);
s = await state();
check('the list holds the filter after a search', same(s.questions, expected['Beta Search']), s.questions);

// Closed, answered and bookmarked rows.
await js(`${VIEW}.showClosed = true`); await pick(QSEL, 'Alpha Game'); await sleep(500);
s = await state();
check('closed questions hold the filter', same(s.questions, ['alpha closed', 'alpha done']), s.questions);
await js(`${VIEW}.showClosed = false, ${VIEW}.setOpt('questions', 'onlyBookmarks', true)`); await sleep(500);
s = await state();
check('bookmarked questions hold the filter', same(s.questions, ['alpha open']), s.questions);
await pick(QSEL, 'Beta Search'); await sleep(500);
s = await state();
check('bookmarks of another project are hidden', same(s.questions, []) && s.qhead === 'Questions · 0', s);
await js(`${VIEW}.setOpt('questions', 'onlyBookmarks', false)`);

// The page-wide list still asks every other panel for the project, never the tasks or questions.
requests = []; await pick(GSEL, 'Alpha Game'); await sleep(2500);
s = await state();
check('page-wide list filters both panels', same(s.questions, expected['Alpha Game']) && s.thead === 'Open tasks (2)' && s.tsel === 'Alpha Game', s);
check('page-wide list reads other panels for the project', panelReads().some(r => /ids=[^&]*context/.test(r) && r.includes('project=alpha')) && !forProject().length, panelReads());
// Another panel's own choice is still a request.
requests = []; await js(`${VIEW}.setOpt('context', 'project', 'Beta Search')`); await sleep(1500);
check('another panel still asks for its project', panelReads().some(r => r.includes('project=beta')), panelReads());

// Reload keeps the choice; a timer refresh keeps it too; also with only the digest the server saved.
for (const forget of [false, true]) {
  await sleep(1000);
  if (forget) await js(`localStorage.removeItem(${VIEW}.storageKey())`);
  requests = []; await open(); await sleep(2000);
  s = await state();
  check('reload keeps the choice' + (forget ? ' from the saved digest' : ''), same(s.questions, expected['Alpha Game']) && s.thead === 'Open tasks (2)' && !forProject().length, [s, forProject()]);
}
await js(`${VIEW}.poll()`); await sleep(2000);
s = await state();
check('a refresh keeps the choice', same(s.questions, expected['Alpha Game']) && s.thead === 'Open tasks (2)', s);
// A changed row arrives through the unfiltered read and reaches an open dialog.
const reread = await js(`(async () => { const v = ${VIEW}; let n = 0; const was = v.refreshQuestion; v.refreshQuestion = () => { n++; };
  delete v.panels.questions; await v.refresh(); const changed = n; n = 0; await v.poll(); v.refreshQuestion = was; return { changed, unchanged: n }; })()`);
check('new rows reach an open dialog, an unchanged refresh does not reread it', reread.changed === 1 && reread.unchanged === 0, reread);

check('no script errors', !errors.length, errors);
// Without project settings the choices come from the loaded rows, all of them, and no row is cut.
await send('Network.setBlockedURLs', { urls: ['*/api/v2/panels*'] });
const plain = await js(`(() => { const v = ${VIEW}; v.meta.project_names = undefined; v.meta.projects = {};
  const row = (id, project) => ({ id, project, state: 'review' });
  v.panels.tasks = { data: { open: [row(1, 'one'), row(2, 'two')], recent_done: [], in_review: 7 } };
  v.layout.opts.tasks = { project: 'one' };
  return { options: v.projectOptions().map(p => p.id), rows: v.d('tasks').open.length, review: v.d('tasks').in_review }; })()`);
check('choices and numbers without project settings', same(plain.options.filter(x => x === 'one' || x === 'two'), ['one', 'two']) && plain.rows === 2 && plain.review === 7, plain);
const keyed = await js(`(() => { const v = ${VIEW}; v.meta.projects = { home: 'Home', one: 'One' };
  v.panels.tasks = { data: { open: [{ id: 1, project_id: 'one', state: 'review' }, { id: 2, project_id: 'home', state: 'review' }], recent_done: [{ id: 3, project_id: 'home' }], in_review: 2 } };
  v.layout.opts.tasks = { project: 'one' }; const d = v.d('tasks');
  return { open: d.open.map(t => t.id), done: d.recent_done.length, review: d.in_review }; })()`);
check('project keys filter the loaded rows', same(keyed, { open: [1], done: 0, review: 1 }), keyed);
ws.close();
process.exit(0);
"""


def main():
	"""Build three projects, run the page checks, print their lines; exit 1 on any failure."""
	node = shutil.which("node")
	if not node:
		print("SKIP check_dashboard_project_filter: no node")
		return 0
	old = sys.argv
	sys.argv = [old[0], D.ROOT]
	import dashfix as F
	sys.argv = old
	folders = {key: os.path.join(F.TMP, key) for key in ("alpha", "beta")}
	for folder in folders.values():
		os.makedirs(os.path.join(folder, "docs"), exist_ok=True)
	F.CONFIG.update(project_name="Home Kit", projects={"alpha": {"name": "Alpha Game", "folder": folders["alpha"]},
	                                                  "beta": {"name": "Beta Search", "folder": folders["beta"]},
	                                                  "otherproj": {"name": "otherproj"}})
	D.fixture()
	atexit.register(D.stop)
	# The shared fixture rows would blur the expected lists: start from an empty ledger.
	F.write_jsonl(F.ENV["MASTER_LEDGER_FILE"], [])

	def ask(title, project, *extra):
		"""Add a question to a project and return its number."""
		out = F.cli("q-add", "--title", title, "--project", project, "--default", "a", *extra, "Q? (a) yes (b) no", check=True)[1]
		return out.split("added Q")[1].split(":")[0]

	for key in ("alpha", "beta"):
		F.cli("t-add", "--title", key + " task", "--project", key, "x", check=True)
	F.cli("t-add", "--title", "alpha review", "--project", "alpha", "x", check=True)
	ask("alpha open", "alpha")
	F.cli("q-answer", ask("alpha done", "alpha"), "a", check=True)
	F.cli("q-done", ask("alpha closed", "alpha"), "done", check=True)
	ask("beta open", "beta")
	F.cli("q-done", ask("beta closed", "beta"), "done", check=True)
	ask("home open", "Home Kit")
	ask("no project", "(master decides)")
	script = os.path.join(F.TMP, "filter.mjs")
	with open(script, "w", encoding="utf-8") as f:
		f.write(SCRIPT)
	url = D.server() + "/"
	done = subprocess.run([node, script, url], capture_output=True, text=True, timeout=300)
	print(done.stdout, end="")
	lines = done.stdout.splitlines()
	if done.returncode == 3:
		print("SKIP check_dashboard_project_filter: " + done.stdout.strip())
		return 0
	failed = sum(line.startswith("FAIL") for line in lines)
	print("check_dashboard_project_filter: %d passed, %d failed, node rc %s %s" % (sum(line.startswith("PASS") for line in lines), failed, done.returncode, done.stderr[-1500:]))
	return 1 if failed or done.returncode else 0


def check():
	"""main() in a process of its own for run.py: it builds its own projects in the shared fixture."""
	r = subprocess.run([sys.executable, "-I", os.path.abspath(__file__)], capture_output=True, text=True, timeout=360)
	status = "FAIL" if r.returncode else "SKIP" if any(line.startswith("SKIP ") for line in r.stdout.splitlines()) else "PASS"
	return status, (r.stdout + r.stderr)[-1500:].strip()


check.time_limit = 400
CHECKS = [("dashboard_project_filter", check)]


if __name__ == "__main__":
	sys.exit(main())
