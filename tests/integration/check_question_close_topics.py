"""The page's one Send button, Close on every open question, the closure line, the topic selector and the topic tag of tasks,
in headless Chrome. Checks skip without Node, Chrome or the CDN libraries. The Chrome driver is that of check_dashboard_browser."""
import shutil
import sys
from unittest.mock import patch

import check_dashboard_browser as B
import dash_lib as D

_RESULT = {}

CHECKS_JS = r"""
const APP = 'Alpine.$data(document.body)';
const PRE = `const app = ${APP}, seen = e => !!e && e.getClientRects().length > 0 && e.checkVisibility({visibilityProperty: true}),
  panel = document.querySelector('[data-panel="questions"]'), dlg = document.querySelector('#dlg'),
  buttons = () => Array.from(dlg.querySelectorAll('.modal-footer button')).filter(seen).map(b => b.textContent.trim()),
  topics = () => panel.querySelector('select.topic-select'), project = () => panel.querySelector('select.project-select:not(.topic-select)');`;
const page = body => js(`(async () => { ${PRE} ${body} })()`);
const expect = async (name, body) => {
  const v = await page(body);
  check('ui ' + name, v === '', JSON.stringify(v));
};
const dialog = async n => {
  await js(`(async () => { await ${APP}.openQuestion(${n}); })()`);
  await waitFor(`!!document.querySelector('#dlg.show') && ${APP}.modal.kind === 'question' && ${APP}.modal.question.id === ${n}`, 8000);
  await sleep(300);
};
const shut = async () => {
  await js(`(() => { const b = document.querySelector('#dlg.show [data-bs-dismiss="modal"]'); if (b) b.click(); })()`);
  await waitFor(`!document.querySelector('#dlg.show') && !document.querySelector('.modal-backdrop')`, 8000);
};

async function load(w, h) {
  await open(w, h);
  await js(`(() => { const app = ${APP}; app.layout.hidden = []; app.saveLayout(); app.refresh(); })()`);
  await waitFor(`!!${APP}.d('questions') && !!${APP}.d('tasks')`, 15000);
  await js(`(() => { const app = ${APP}; app.setOpt('tasks', 'group', 'all'); app.setOpt('tasks', 'limit', 0); app.setOpt('questions', 'project', ''); })()`);
  await sleep(800);
}

async function uiRun() {
  await load(1280, 900);
  const ids = await js(`(() => { const d = ${APP}.d('questions'), find = title => d.open.concat(d.other).find(q => q.title === title).id;
    return [find('Still asked'), find('Now waiting'), find('Now closed')]; })()`);
  for (const [n, what, close] of [[ids[0], 'an open question', true], [ids[1], 'a waiting question', true], [ids[2], 'a closed question', false]]) {
    await dialog(n);
    await expect(`the dialog of ${what} has one Send button`, `const b = buttons().filter(t => t !== 'Close question'); return b.join() === 'Send' ? '' : b;`);
    await expect(`the dialog of ${what} ${close ? 'offers' : 'hides'} Close`, `return buttons().includes('Close question') === ${close} ? '' : buttons();`);
    await expect(`the dialog of ${what} has no Continuous`, `return /continuous/i.test(dlg.innerText) ? 'Continuous shown' : '';`);
    await shut();
  }
  await dialog(ids[2]);
  await expect('the dialog says when a question closed by itself', `app.modal.question.closure = 'auto'; app.modal.question.closure_days = 7; await new Promise(r => setTimeout(r, 400));
    return dlg.innerText.includes('Closed by itself after 7 days without a message') ? '' : ['no line', dlg.querySelectorAll('.question-closure').length, app.modal.question.turn, dlg.querySelector('.question-closure')?.outerHTML];`);
  await shut();
  await expect('the add form and the list have no Continuous', `app.openModal('addQuestion', { answer: '', project: app.UNDECIDED, topic: '', bookmarked: false });
    await new Promise(r => setTimeout(r, 500)); return /continuous/i.test(dlg.innerText + panel.innerText) ? 'Continuous shown' : '';`);
  await shut();

  await expect('the topic selector stands right of the project selector with every topic once', `const s = topics(), p = project();
    const names = Array.from(s.options).map(o => o.text);
    if (p.nextElementSibling !== s || s.getBoundingClientRect().left < p.getBoundingClientRect().right) return 'not beside';
    return names.join('|') === '(All topics)|Engines|Paint' ? '' : names;`);
  await expect('a chosen topic filters the list and is saved', `const s = topics(); s.value = 'Paint'; s.dispatchEvent(new Event('change'));
    await app.$nextTick();
    const rows = app.questionsShown();
    return rows.length === 1 && rows[0].topic === 'Paint' && app.opt('questions', 'topic') === 'Paint' ? '' : rows.map(q => q.topic);`);
  await expect('the topic choice is saved with the view like the project choice', `const kept = await sharedLayout(JSON.stringify(app.layout));
    if (!kept.opts.questions.topic?.sha256) return ['kept as', kept.opts.questions.topic];
    app.layout.opts.questions.topic = kept.opts.questions.topic; await app.restoreViewFilters();
    return app.opt('questions', 'topic') === 'Paint' ? '' : ['restored as', app.opt('questions', 'topic')];`);
  await load(1280, 900);
  await js(`(() => { const app = ${APP}; app.setOpt('questions', 'topic', 'Engines'); })()`);
  await expect('the topic choice survives a reload', `return topics().value === 'Engines' ? '' : topics().value;`);
  await open(1280, 900);
  await waitFor(`!!${APP}.d('questions')`, 15000);
  await sleep(1500);
  await expect('the saved topic is restored', `return topics().value === 'Engines' && app.questionsShown().every(q => q.topic === 'Engines') ? '' : [topics().value, app.opt('questions', 'topic')];`);
  await expect('another project sets the topic back', `const p = project(); p.value = p.options[1].value; p.dispatchEvent(new Event('change'));
    await app.$nextTick(); return topics().value === '' && !app.topicChoice() ? '' : [topics().value, app.topicChoice()];`);
  await expect('a topic that is gone sets the choice back', `app.setOpt('questions', 'project', ''); app.setOpt('questions', 'topic', 'Gone');
    await new Promise(r => setTimeout(r, 300)); return topics().value === '' && !app.topicChoice() ? '' : [topics().value, app.topicChoice()];`);
  await expect('the task row shows the topic as a grey tag and the quick filter finds it', `const tag = document.querySelector('[data-panel="tasks"] .task-topic');
    const all = Array.from(document.querySelectorAll('[data-panel="tasks"] .task-topic')).filter(seen);
    if (!all.length || all[0].textContent !== 'Workshop' || !all[0].classList.contains('bg-secondary-lt')) return ['no tag', all.length, !!tag, app.d('tasks').open.map(t => [t.id, t.topic]), app.opt('tasks', 'group')];
    app.taskQuery = 'worksh'; await app.$nextTick();
    const rows = app.tasksMatching(); app.taskQuery = '';
    return rows.length === 1 && rows[0].id === 1 ? '' : rows.map(t => t.id);`);
  await load(390, 800);
  await expect('at 390 px the topic selector has its own line and nothing scrolls sideways', `const s = topics().getBoundingClientRect(), p = project().getBoundingClientRect();
    if (s.top < p.bottom) return ['same line', s.top, p.bottom];
    return document.documentElement.scrollWidth <= window.innerWidth ? '' : ['sideways', document.documentElement.scrollWidth];`);
}
"""


def _script():
	"""The Chrome driver of the dashboard browser check with the checks of this file as its run."""
	head = B.SCRIPT[:B.SCRIPT.index("async function checkView")]
	main = B.SCRIPT[B.SCRIPT.index("try {\n  // A busy machine"):B.SCRIPT.index("async function checkPanels")]
	call = "if (viewOnly) await checkView();\n  else await checkPanels();"
	assert call in main, "the browser driver changed"
	return head + CHECKS_JS + main.replace(call, "await uiRun();")


def _data(f):
	"""An open, a waiting and a closed question, two topics and a task with a topic of its own."""
	for title in ("Still asked", "Now waiting", "Now closed"):
		f.cli("q-add", "--title", title, "--default", "a", "Go? (a) yes", check=True)
	ledger_ids = {}
	for line in f.cli("q-list", check=True)[1].splitlines():
		for title in ("Still asked", "Now waiting", "Now closed"):
			if title in line:
				ledger_ids[title] = line.split()[0][1:]
	f.cli("q-topic", ledger_ids["Still asked"], "Engines", check=True)
	f.cli("q-topic", ledger_ids["Now waiting"], "Paint", "--new-topic", check=True)
	f.cli("q-answer", ledger_ids["Now waiting"], "a", check=True)
	f.cli("q-done", ledger_ids["Now closed"], "finished", check=True)
	f.cli("t-topic", "1", "Workshop", "--new-topic", check=True)


def _run():
	"""One browser run against a fixture of its own (cached); return (result lines or None, skip reason or error)."""
	if "rows" in _RESULT:
		return _RESULT["rows"], _RESULT["err"]
	node = shutil.which("node")
	if not node:
		_RESULT.update(rows=None, err="node not installed")
		return None, _RESULT["err"]
	D.stop()
	try:
		_data(D.fixture())
		with patch.object(B, "SCRIPT", _script()):
			rows, err = B._browser(node, False)
	finally:
		D.stop()
	_RESULT.update(rows=rows, err=err)
	return rows, err


def check():
	"""Every browser result of this file passed."""
	rows, err = _run()
	if rows is None:
		return "SKIP", err
	bad = [ln for ln in rows if ln.startswith("FAIL")]
	if err or bad:
		return "FAIL", err or "; ".join(b[5:300] for b in bad)
	return "PASS", "%d browser results" % len(rows)


check.time_limit = 200
CHECKS = [("question_close_topics", check)]

if __name__ == "__main__":
	rows, err = _run()
	print("\n".join(rows or []))
	print(err or "")
	sys.exit(1 if rows is None or err or any(r.startswith("FAIL") for r in rows) else 0)
