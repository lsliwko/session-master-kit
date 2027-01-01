"""Question dialog actions with controlled replies from the server. Runs the page's own component without a network or timers."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import itlib  # noqa: E402


SCRIPT = r"""
const vm = require('vm'), fs = require('fs'), assert = require('assert').strict;
const source = fs.readFileSync(0, 'utf8');
const ctx = {
  window: { addEventListener() {} }, performance, console, MutationObserver: class { observe() {} }, crypto: require('crypto').webcrypto,
  document: { documentElement: { dataset: {} }, querySelector: () => null, getElementById: () => null,
              addEventListener(name, f) { if (name === 'alpine:init') ctx.init = f; } },
  requestAnimationFrame: f => f(), Alpine: { data(name, factory) { if (name === 'dash') ctx.dash = factory; }, raw: x => x }
};
vm.runInNewContext(source, ctx);
ctx.init();

function dialog() {
  const app = ctx.dash();
  Object.assign(app, { $nextTick(f) { f(); }, toast() {}, refresh() {}, questionRow() { return null; },
    openQuestion(id) { this.opened = id; },
    modal: { kind: 'question', error: '', topic: '', answer: 'First line\nDetails',
             question: { id: 2, revision: 4, messages: [], topic: '', attachment_count: 0 } } });
  app.calls = [];
  ctx.api = (method, url, body) => {
    app.calls.push([method, url, body]);
    return new Promise((resolve, reject) => { app.accept = resolve; app.reject = reject; });
  };
  return app;
}

async function chosen() {
  const app = dialog();
  const selected = app.openMerge(3);
  app.accept({ id: 3, revision: 5, messages: [] });
  await selected;
  app.calls.length = 0;
  return app;
}

const cases = {
  async cancel() {
    const app = await chosen();
    app.cancelMerge();
    app.startSplit();
    assert.equal(app.modal.split.title, 'First line');
    app.cancelSplit();
    assert.equal(app.modal.answer, 'First line\nDetails');
    assert.ok(!app.modal.merge && !app.modal.split);
    assert.equal(app.calls.length, 0);
  },
  async stale() {
    const app = await chosen();
    const first = app.confirmMerge(), again = app.confirmMerge();
    assert.equal(app.calls.length, 1);
    const [method, url, body] = app.calls[0];
    assert.deepEqual([method, url, body.other, body.revision, body.other_revision], ['POST', '/questions/2/merge', 3, 4, 5]);
    app.reject(new Error('Source changed'));
    await Promise.all([first, again]);
    assert.match(app.modal.merge.error, /Source changed/);
    assert.equal(app.modal.answer, 'First line\nDetails');
    assert.equal(app.busy, false);
  },
  async cancelPending() {
    const app = await chosen();
    const pending = app.confirmMerge();
    app.cancelMerge();
    app.reject(new Error('Conflict'));
    await pending;
    assert.equal(app.modal.answer, 'First line\nDetails');
    assert.equal(app.busy, false);
  },
  async splitError() {
    const app = dialog();
    app.startSplit();
    app.modal.split.title = 'Edited';
    const first = app.confirmSplit(), again = app.confirmSplit();
    assert.equal(app.calls.length, 1);
    const [method, url, body] = app.calls[0];
    assert.deepEqual([method, url, body.title, body.text, body.revision], ['POST', '/questions/2/split', 'Edited', 'First line\nDetails', 4]);
    app.reject(new Error('Question changed'));
    await Promise.all([first, again]);
    assert.match(app.modal.error, /Question changed/);
    assert.equal(app.modal.split.title, 'Edited');
    assert.equal(app.modal.answer, 'First line\nDetails');
  },
  async splitReceipt() {
    const app = dialog();
    app.startSplit();
    app.refreshQuestion = () => { app.modal.question.split_into = [7, 8]; };
    const pending = app.confirmSplit();
    app.accept({ question_id: 7 });
    await pending;
    assert.equal(app.opened, 7);
  },
  async changedElsewhere() {
    const app = dialog();
    const row = { id: 2, revision: 4, merged_into: 9, turn: 'closed' };
    app.questionRow = () => row;
    ctx.api = async () => ({ ...app.modal.question, ...row });
    await app.refreshQuestion();
    assert.equal(app.canWrite(app.modal.question), false);
  },
  async latePreview() {
    const app = dialog();
    const preview = app.openMerge(3);
    app.cancelMerge();
    app.openMerge();
    app.accept({ id: 3, revision: 5 });
    await preview;
    assert.equal(app.modal.merge.chosen, null);
  },
  async keyboard() {
    const app = dialog();
    const targets = [3, 5, 8].map(id => ({ focus() { app.focused = id; }, click() { app.selected = id; }, getAttribute() { return 'false'; } }));
    for (const [key, id] of [['ArrowLeft', 8], ['ArrowRight', 5], ['End', 8], ['Home', 3]]) {
      app.focused = app.selected = null;
      app.tabKey({ key, target: targets[0], currentTarget: { querySelectorAll: () => targets }, preventDefault() {} });
      assert.deepEqual([app.focused, app.selected], [id, id]);
    }
  },
  async tabMedia() {
    const app = dialog();
    assert.equal(app.questionPictureUrl({ index: 1 }, 3), '/api/v2/questions/3/pictures/1');
    assert.equal(app.questionFileUrl('a b.md', 3), '/api/v2/questions/3/file?reference=a%20b.md');
  }
};

(async () => {
  for (const [name, test] of Object.entries(cases)) {
    try { await test(); console.log('PASS ' + name); }
    catch (e) { console.log('FAIL ' + name + ' ' + e.message); process.exitCode = 1; }
  }
  console.log('Finished ' + Object.keys(cases).length);
})();
"""


def check_merge_actions():
	"""Cancel, stale and overlapping writes, keyboard navigation and media on a tab."""
	node = shutil.which("node")
	if not node:
		raise itlib.Skip("node not installed")
	source = Path(itlib.KIT, "assets", "v2", "app.js").read_bytes()
	r = subprocess.run([node, "-e", SCRIPT], input=source, capture_output=True, timeout=50)
	rows = r.stdout.decode("utf-8", "replace").splitlines()
	assert rows and not r.returncode and rows[-1] == f"Finished {len(rows) - 1}", (
		" ".join(rows) or r.stderr.decode("utf-8", "replace")[-500:] or "No page results")
	return f"{len(rows) - 1} question dialog checks"


CHECKS = [("dashboard_question_merge_actions", itlib.wrap(check_merge_actions))]
