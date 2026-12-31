"""What the dashboard page does for its layout and wording rules, in headless Chrome: readable text in dark and light, number columns,
tags, button labels, the top strip, question and task rows, dialogs, provider rows, the Task Loop, SQLite and empty panels.
No pictures are compared. Checks skip without Node, Chrome or the CDN libraries. The Chrome driver is that of check_dashboard_browser."""
import json
import os
import shutil
import threading
from unittest.mock import patch

import check_dashboard_browser as B
import dash_lib as D

_RESULT = {}

CHECKS_JS = r"""
const APP = 'Alpine.$data(document.body)';
// Page helpers: `seen` = shown on screen, `panel` = one dashboard panel, `text` = trimmed visible text.
const PRE = `const app = ${APP}, seen = e => !!e && e.getClientRects().length > 0 && e.checkVisibility({visibilityProperty: true, contentVisibilityAuto: true}),
  panel = id => document.querySelector('[data-panel="' + id + '"]'), all = (s, root = document) => Array.from(root.querySelectorAll(s)).filter(seen),
  text = e => e.innerText.trim(), box = e => e.getBoundingClientRect();`;
const page = body => js(`(() => { ${PRE} ${body} })()`);
const expect = async (name, body, good = v => v === '') => {
  const v = await page(body);
  check('ui ' + name, v !== undefined && !(v && v.error) && good(v), JSON.stringify(v));
};
// Texts whose contrast against what lies under them is below 3:1. A 1x1 canvas mixes the backgrounds, so every CSS colour form works.
const LOW = scope => `const c = document.createElement('canvas'); c.width = c.height = 1; const g = c.getContext('2d', {willReadFrequently: true});
  const paint = colour => { g.fillStyle = colour; g.fillRect(0, 0, 1, 1); return g.getImageData(0, 0, 1, 1).data; };
  const lum = d => [0, 1, 2].reduce((sum, i) => { const v = d[i] / 255; return sum + [0.2126, 0.7152, 0.0722][i] * (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4); }, 0);
  const bad = [];
  for (const e of all('*', ${scope})) {
    const own = Array.from(e.childNodes).filter(n => n.nodeType === 3).map(n => n.textContent.trim()).join(' ').trim();
    if (!own || !/[A-Za-z0-9]/.test(own) || e.closest('[disabled], .disabled, option, svg, .chart, .chart-heat')) continue;
    const chain = []; for (let p = e; p; p = p.parentElement) chain.unshift(p);
    g.globalAlpha = 1; paint(document.documentElement.dataset.bsTheme === 'dark' ? '#000' : '#fff');
    let alpha = 1;
    for (const p of chain) { const s = getComputedStyle(p); alpha *= Number(s.opacity); g.globalAlpha = alpha; paint(s.backgroundColor); }
    const back = Array.from(g.getImageData(0, 0, 1, 1).data);
    g.globalAlpha = alpha; const ink = paint(getComputedStyle(e).color);
    const a = lum(ink), b = lum(back), ratio = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
    if (ratio < 3) bad.push(own.slice(0, 30) + ' ' + ratio.toFixed(2) + (window.smkWhy ? ' ' + [e.className, getComputedStyle(e).color, back, alpha] : ''));
  }
  return [...new Set(bad)].slice(0, 12);`;

async function load(w, h) {
  await open(w, h);
  await js(`(() => { const app = ${APP}; app.layout.hidden = []; app.saveLayout(); app.refresh(); })()`);
  await waitFor(`['notes', 'models'].every(id => !!${APP}.d(id)) && !!document.querySelector('[data-nudge]')`, 15000);
  await js(`(() => { const app = ${APP}; app.setOpt('tasks', 'group', 'all'); app.setOpt('tasks', 'limit', 0); })()`);
  await sleep(1200);
}
const openDialog = async (call, ready) => {
  await js(`(async () => { await ${APP}.${call}; })()`);
  return waitFor(`!!document.querySelector('#dlg.show') && ${ready}`, 8000);
};
const closeDialog = async () => {
  await js(`(() => { const b = document.querySelector('#dlg.show [data-bs-dismiss="modal"]'); if (b) b.click(); })()`);
  await waitFor(`!document.querySelector('#dlg.show') && !document.querySelector('.modal-backdrop')`, 8000);
};

async function uiColours() {
  await js(`document.head.insertAdjacentHTML('beforeend', '<style>*, *::before, *::after { transition: none !important }</style>')`);	// no colour read half way through a theme change
  for (const theme of ['dark', 'light']) {
    await js(`(() => { const app = ${APP}; if (app.theme !== '${theme}') app.toggleTheme(); })()`);
    await sleep(600);
    await expect(`contrast: every text of the panels is readable in ${theme}`, LOW(`document.body`), v => v.length === 0);
    for (const [what, call, ready] of [['question', 'openQuestion(4)', `${APP}.modal.kind === 'question'`], ['task', 'openTask(1)', `${APP}.modal.kind === 'task'`]]) {
      const opened = await openDialog(call, ready);
      await sleep(500);
      await expect(`contrast: every text of the ${what} dialog is readable in ${theme}`, `if (!${opened}) return ['not opened']; ` + LOW(`document.querySelector('#dlg')`), v => v.length === 0);
      await closeDialog();
    }
  }
}

async function uiWide() {
  await expect('number columns are right-aligned', `const bad = [];
    for (const table of all('table')) {
      const rows = all('tbody tr', table).filter(r => r.cells.length > 1);
      const heads = Array.from(table.tHead?.rows[0]?.cells || []);
      heads.forEach((head, i) => {
        const cells = rows.map(r => r.cells[i]).filter(c => c && seen(c) && !['', '—', '–'].includes(text(c)));
        if (!cells.length || !cells.every(c => /^~?[$]?[0-9][0-9.,]*( ?([kMB%]|ms|s|KB|MB|GB))?$/.test(text(c)))) return;
        if (!['right', 'end'].includes(getComputedStyle(cells[0]).textAlign)) bad.push((table.closest('[data-panel]')?.dataset.panel || '?') + ':' + text(head));
      });
    }
    return bad.join(', ');`);
  await expect('dates are written as year-month-day everywhere in the text of the panels', `const month = '(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)';
    const other = new RegExp('\\\\b' + month + ' [0-9]{1,2}\\\\b|\\\\b[0-9]{1,2} ' + month + '\\\\b|\\\\b[0-9]{1,2}/[0-9]{1,2}/[0-9]{2,4}\\\\b|\\\\b[0-9]{1,2}[.][0-9]{1,2}[.][0-9]{4}\\\\b', 'g');
    return /[0-9]{4}-[0-9]{2}-[0-9]{2}/.test(document.body.innerText) ? (document.body.innerText.match(other) || []).slice(0, 8).join(', ') : 'no date on the page';`);
  await expect('state and priority tags have one text size, and no tag looks like a button', `const tags = all('[data-panel] .badge').filter(e => !e.closest('.btn'));
    const words = tags.filter(e => /^(In Progress|Medium|High|Low|Paused|Not started|Blocked by|Done|not handled yet)/.test(text(e)) && e.closest('.list-group-item'));
    const sizes = [...new Set(words.map(e => getComputedStyle(e).fontSize))];
    const face = e => { const s = getComputedStyle(e); return parseFloat(s.borderTopWidth) > 0 && !/transparent|, 0\\)$|\\/ 0\\)$/.test(s.borderTopColor) || s.boxShadow !== 'none'; };
    const like = tags.filter(e => e.matches('button, .btn') || face(e)).map(text);
    return words.length > 3 && sizes.length === 1 && !like.length ? '' : JSON.stringify({words: words.length, sizes, like: like.slice(0, 5)});`);
  await expect('button labels and tags start with a capital letter', `const bad = all('[data-panel] .btn, [data-panel="tasks"] .badge, [data-panel="questions"] .badge, .needs-strip .btn')
      .map(text).filter(t => /^[a-z]/.test(t) && !/^(claude|gpt|gemini|qwen|all-minilm|smollm|inbox|not handled yet|tokens n|t[0-9]+-)/.test(t));
    return [...new Set(bad)].join(', ');`);
  await expect('the Inbox button stands in the top strip', `return all('.needs-strip button').some(b => /inbox/i.test(text(b))) ? '' : all('.needs-strip button').map(text).join('|');`);
  await expect('the top strip is one row and "In review" is a button like the others', `const buttons = all('.needs-strip .btn');
    const rows = [...new Set(buttons.map(b => Math.round((box(b).top + box(b).bottom) / 2 / 8)))];
    const review = buttons.find(b => /in review/i.test(text(b)));
    return rows.length === 1 && review && review.matches('button') ? '' : JSON.stringify({rows, labels: buttons.map(text)});`);
  await expect('questions switches and filter box share one row', `const root = panel('questions');
    const controls = [...all('.form-switch', root), root.querySelector('input[x-model="questionQuery"]')];
    const mids = controls.map(e => (box(e).top + box(e).bottom) / 2);
    return controls.length === 4 && Math.max(...mids) - Math.min(...mids) < 12 && all('.form-switch', root).every(e => text(e).split(/\\s+/).length <= 3)
      ? '' : JSON.stringify({mids, labels: all('.form-switch', root).map(text)});`);
  await expect('the bookmark star is yellow, large and has no button face', `const star = all('.question-bookmark', panel('questions'))[0]; if (!star) return 'no star';
    star.style.transition = 'none'; star.classList.add('is-set');
    const s = getComputedStyle(star), [r, g, b] = s.color.match(/[0-9.]+/g).map(Number), body = parseFloat(getComputedStyle(document.body).fontSize);
    const ok = r > 150 && g > 100 && b < 120 && parseFloat(s.fontSize) > body && s.backgroundColor === 'rgba(0, 0, 0, 0)' && (parseFloat(s.borderTopWidth) === 0 || s.borderTopColor === 'rgba(0, 0, 0, 0)');
    return ok ? '' : [s.color, s.fontSize, s.backgroundColor, s.borderTopWidth, s.borderTopColor].join(' ');`);
  await expect('a task blocked by a question and a task shows one "Blocked by" label with both as links', `const row = all('.list-group-item', panel('tasks')).find(r => /Alpha open task/.test(r.innerText));
    const tags = all('.badge', row).filter(b => /blocked/i.test(text(b)));
    if (!tags.some(b => /Q1/.test(text(b)))) return row.innerText;
    const links = tags.length === 1 ? all('a', tags[0]).map(text) : [];
    return tags.length === 1 && /^Blocked by Q1, T7$/.test(text(tags[0])) && links.join() === 'Q1,T7' ? '' : JSON.stringify({tags: tags.map(text), links});`);
  await expect('a task title stands above its tags', `const row = all('.list-group-item', panel('tasks')).find(r => /Eta open task/.test(r.innerText));
    const title = all('a.fw-bold', row)[0], tags = all('.badge', row);
    return title && tags.length && tags.every(t => box(t).top >= box(title).bottom - 1) ? '' : 'tags ' + tags.length;`);
  await expect('completed rows have the tags below the title and no Reopen button', `const rows = all('.list-group-item', panel('tasks')).filter(r => /(Epsilon|Zeta) done task/.test(r.innerText));
    const bad = rows.filter(r => { const title = all('a', r).find(a => /done task/.test(a.innerText));
      return !title || all('.badge', r).some(t => box(t).top < box(title).bottom - 1) || all('button, .dropdown-item', r).some(b => /reopen/i.test(b.textContent)); });
    return rows.length === 2 && !bad.length ? '' : rows.length + ' rows, wrong: ' + bad.map(text).join(' / ');`);
  await expect('the task settings gear is not alone on a row', `const gear = all('.card-header button, .card-header a', panel('tasks')).find(b => /option|setting/i.test((b.getAttribute('aria-label') || '') + b.title));
    if (!gear) return 'no gear';
    const mid = e => (box(e).top + box(e).bottom) / 2;
    return all('.card-header *', panel('tasks')).some(e => e !== gear && !gear.contains(e) && !e.contains(gear) && text(e) && Math.abs(mid(e) - mid(gear)) < 10) ? '' : 'alone';`);
  await expect('a task row names its questions, the answered ones dimmed, the full text on hover', `const row = all('.list-group-item', panel('tasks')).find(r => /Beta doing task/.test(r.innerText));
    const links = all('a[href^="#Q"]', row), open = links.find(a => /\\(open\\)/.test(a.innerText)), closed = links.find(a => !/\\(open\\)/.test(a.innerText));
    if (!open || !closed) return links.map(text).join();
    return /^Q\\d+$/.test(text(closed)) && getComputedStyle(open).color !== getComputedStyle(closed).color && /Answered or closed/.test(closed.title)
      ? '' : JSON.stringify({open: getComputedStyle(open).color, closed: getComputedStyle(closed).color, title: closed.title, text: text(closed)});`);
  await expect('each provider row has exactly one Settings button', `const root = panel('providers'), buttons = all('button[aria-label^="Settings of "]', root);
    const names = buttons.map(b => b.getAttribute('aria-label')), old = all('button', root).map(text).filter(t => /^(Limits|Model tiers|Quota)$/.test(t));
    return buttons.length > 0 && new Set(names).size === names.length && buttons.length === all('.list-group-item, .provider-row', root).filter(r => all('button[aria-label^="Settings of "]', r).length).length && !old.length
      ? '' : JSON.stringify({count: names.length, providers: (app.d('providers').providers || []).length, old});`);
  await expect('the agent results table fits its half-width panel, names on one line, tokens short', `const root = panel('models'), body = root.querySelector('.panel-body');
    const table = all('table', root)[0]; if (!table) return 'no table';
    const wide = [body, table.parentElement].some(e => e.scrollWidth > e.clientWidth + 1);
    const tall = all('tbody td:first-child > div:first-child', table).filter(c => box(c).height > 1.5 * parseFloat(getComputedStyle(c).lineHeight)).map(text);
    const long = all('tbody td', table).map(text).filter(t => /^[0-9]{5,}$/.test(t));
    return !wide && !tall.length && !long.length ? '' : JSON.stringify({wide, tall, long});`);
  await expect('the SQLite databases stand above the search and maintenance settings, which are folded', `const root = panel('sqlite'), table = all('table', root)[0];
    const folds = all('details', root);
    return table && folds.length && folds.every(f => !f.open && (table.compareDocumentPosition(f) & Node.DOCUMENT_POSITION_FOLLOWING)) ? '' : JSON.stringify({table: !!table, folds: folds.map(f => f.open)});`);
  await expect('the Task Loop time boxes are wide enough for "minutes"', `const g = document.createElement('canvas').getContext('2d'), lists = all('select.time-unit', panel('task-loop'));
    const tight = lists.filter(s => { const st = getComputedStyle(s); g.font = st.font || st.fontSize + ' ' + st.fontFamily;
      return s.clientWidth - parseFloat(st.paddingLeft) - parseFloat(st.paddingRight) < g.measureText('minutes').width; }).length;
    return lists.length && !tight ? '' : lists.length + ' lists, ' + tight + ' too narrow';`);
  await expect('event notices can be switched off but not deleted, reminders can be deleted', `const rows = kind => Array.from(panel('task-loop').querySelectorAll('[data-nudges="' + kind + '"] [data-nudge]'));
    const buttons = r => Array.from(r.querySelectorAll('button')).filter(b => text(b) === 'Delete' || b.textContent.trim() === 'Delete').length;
    const special = rows('special'), other = Array.from(panel('task-loop').querySelectorAll('[data-nudge]')).filter(r => !special.includes(r));
    return special.length && other.length && special.every(r => r.querySelector('input[type="checkbox"]') && !buttons(r)) && other.some(buttons) ? '' : special.length + '/' + other.length;`);
  await expect('Live Docs usefulness is gone', `return /usefulness/i.test(document.body.textContent) ? 'still there' : '';`);
  await js(`${APP}.toast('A request timed out', 'danger')`);
  await sleep(600);
  await expect('the close button of an error notice takes its own click and nothing under it does', `const button = all('.smk-toasts [aria-label="Dismiss"]')[0]; if (!button) return 'no notice';
    const r = box(button), hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    if (hit !== button && !button.contains(hit)) return 'covered';
    button.click(); return '';`);
  await sleep(300);
  await expect('a closed error notice is gone', `return all('.smk-toasts .alert').length ? 'still shown' : '';`);
}

async function uiDialogs() {
  await openDialog('openQuestion(4)', `${APP}.modal.kind === 'question'`);
  await js(`document.querySelectorAll('#dlg details').forEach(d => d.open = true)`);
  await sleep(300);
  await expect('the question dialog can set the project, "(master decides)" included', `return all('#dlg select').some(s => Array.from(s.options).some(o => /master decides/i.test(o.text))) ? '' : 'no project list';`);
  await expect('question messages show Markdown', `const root = document.querySelector('#dlg');
    return all('strong', root).length && all('table', root).length && all('li', root).length >= 2 ? '' : root.innerText.slice(0, 200);`);
  await closeDialog();
  await js(`Array.from(document.querySelectorAll('button')).find(b => b.textContent.trim() === '+ Add question').click()`);
  await waitFor(`!!document.querySelector('#dlg.show')`, 8000);
  await expect('Add question offers "Bookmark this question", unchecked, with the project left to the master', `const label = all('#dlg label').find(l => text(l) === 'Bookmark this question');
    const tick = label && label.querySelector('input'), project = all('#dlg select').map(s => s.selectedOptions[0]?.text);
    return tick && !tick.checked && project.some(t => /master decides/i.test(t)) ? '' : JSON.stringify({tick: !!tick, project});`);
  await closeDialog();
}

async function uiEmpty() {
  await js(`(() => { const app = ${APP}; for (const [key, entry] of Object.entries(app.panels)) {
    if (!/^models/.test(key) || !entry.data) continue;
    entry.data.rows = []; } })()`);
  await sleep(600);
  for (const id of ['models']) {
    await expect(`the empty ${id} panel shows one message and no bare table headings`, `const root = panel('${id}');
      const bare = all('table', root).filter(t => !all('tbody tr', t).some(r => r.cells.length > 1));
      return !bare.length && /\\bNo\\b/.test(root.innerText) ? '' : JSON.stringify({bare: bare.length, text: root.innerText.slice(0, 120)});`);
  }
}

async function uiTitles() {
  await load(1280, 900);
  for (const id of ['usage-recent']) {
    await expect(`the gear of ${id} stands beside the title`, `const root = panel('${id}'), title = all('.card-title', root)[0];
      const gear = all('.card-header button', root).find(b => /option|setting/i.test((b.getAttribute('aria-label') || '') + b.title));
      return title && gear && Math.abs((box(title).top + box(title).bottom - box(gear).top - box(gear).bottom) / 2) < 12 ? '' : 'gear below the title';`);
  }
  await expect('contrast: every text of the page is readable', LOW(`document.body`), v => v.length === 0);
}

async function uiRun() {
  await load(1280, 900);
  const notice = await js(`(() => { const n = document.getElementById('cdn-notice'); return n && !n.hidden ? n.textContent : ''; })()`);
  if (notice) { console.log('NOCDN ' + notice); return; }
  // An exception in one group must not hide the other groups.
  for (const group of [uiWide, uiDialogs, uiColours, uiEmpty, uiTitles]) {
    try { await group(); } catch (e) { check('ui ' + group.name + ' ran to its end', false, String(e.stack || e)); }
  }
  check('ui no script or console error', errors.length === 0, errors.slice(0, 3).join(' ; '));
}
"""


def _script():
	"""The Chrome driver of the dashboard browser check (helpers, start and end) with the checks of this file as its run."""
	head = B.SCRIPT[:B.SCRIPT.index("async function checkView")]
	main = B.SCRIPT[B.SCRIPT.index("try {\n  // A busy machine"):B.SCRIPT.index("async function checkPanels")]
	call = "if (viewOnly) await checkView();\n  else await checkPanels();"
	assert call in main, "the browser driver changed"
	return head + CHECKS_JS + main.replace(call, "await uiRun();")


def _data(f):
	"""Rows the checks need: a task blocked by a question and a task, an answered question linked to a task, a message with Markdown."""
	f.cli("t-block", "1", "--on", "Q1,T7", "needs both", check=True)
	f.cli("q-add", "--title", "Markdown body", "--task", "2", "--default", "a", "--newlines",
	      "**Bold** words\n\n- one\n- two\n\n| Name | Value |\n| --- | --- |\n| a | 1 |\n\n(a) yes (b) no", check=True)
	f.cli("q-add", "--title", "Answered link", "--task", "2", "--default", "a", "Done? (a) yes (b) no", check=True)
	f.cli("q-answer", "5", "a", check=True)
	with open(os.path.join(f.STATE, "test-pack-timings.json"), "w", encoding="utf-8") as stream:
		json.dump([dict(project_id="home", name="sample-pack", source="local_pack", time=f.utc(-60), duration_s=1, result="passed")], stream)
	from ledger_fixture import add_runs
	add_runs(f.ENV["MASTER_LEDGER_FILE"], [dict(project_id="home", provider="claude", agent="t5-eps-job", model="claude-sonnet-5-5", result="good", tokens=35000)])


def _run():
	"""One browser run against a fixture of its own (cached); return (result lines or None, skip reason or error)."""
	if "rows" in _RESULT:
		return _RESULT["rows"], _RESULT["err"]
	node = shutil.which("node")
	if not node:
		_RESULT.update(rows=None, err="node not installed")
		return None, _RESULT["err"]
	D.stop()	# the shared fixture may hold rows of other checks; this file builds its own
	try:
		_data(D.fixture())
		with patch.object(B, "SCRIPT", _script()):
			rows, err = B._browser(node, False)
	finally:
		D.stop()
	_RESULT.update(rows=rows, err=err)
	return rows, err


def _group(word):
	"""A check that passes when every browser result of one topic passed."""
	def run():
		"""Evaluate the results whose name has the word of the topic (the empty word: all others)."""
		rows, err = _run()
		if rows is None:
			return "SKIP", err
		if err:
			return "FAIL", err
		if any(ln.startswith("FAIL browser run") for ln in rows):
			return "FAIL", next(ln for ln in rows if ln.startswith("FAIL browser run"))
		words = ("contrast", "dialog", "question", "task")
		mine = [ln for ln in rows if (word in ln.split(" | ")[0] if word else not any(w in ln.split(" | ")[0] for w in words))]
		if not mine:
			return "FAIL", "no browser results for this topic"
		bad = [ln for ln in mine if ln.startswith("FAIL")]
		return ("FAIL", "; ".join(b[5:300] for b in bad)) if bad else ("PASS", "%d browser results" % len(mine))
	run.time_limit = 1000
	run.fixture_group = ("ui-decisions",)
	return run


CHECKS = [("ui_decisions_contrast", _group("contrast")), ("ui_decisions_dialogs", _group("dialog")),
          ("ui_decisions_questions", _group("question")), ("ui_decisions_tasks", _group("task")), ("ui_decisions_panels", _group(""))]

if __name__ == "__main__":
	import sys
	rows, err = _run()
	print("\n".join(rows or []))
	print(err or "")
	sys.exit(1 if rows is None or err or any(r.startswith("FAIL") for r in rows) else 0)
