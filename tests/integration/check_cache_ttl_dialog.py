#!/usr/bin/env python3
"""The prompt cache choice in the limits dialog: app.js runs in node. Usage: python3 -I check_cache_ttl_dialog.py"""
import json
import os
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import itlib  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)

APP = os.path.join(itlib.ROOT, "session-master-kit", "assets", "v2", "app.js")
HARNESS = tkit.load_path("taskloop_panel_test", os.path.join(itlib.ROOT, "tests", "default", "test-kit-taskloop-panel.py")).HARNESS


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Page(unittest.TestCase):
    """The choice in the limits dialog."""

    def test_dialog(self):
        """The dialog shows each cache choice, saves a changed one and keeps unsaved text."""
        script = """
const p = page(), posts = [];
const row = (role, cache) => ({role: role, value: 1, label: role, cache: cache});
const offered = {offered: true, chosen: '5m', in_use: null, recommended: '1h', reason: 'r', note: 'n'};
const texts = [p.cacheText(offered), p.cacheText({offered: true, chosen: null, in_use: '1h', recommended: null, reason: 'r'}),
  p.cacheText({offered: false, note: 'no setting', recommended: '5m'}), p.cacheText({offered: false, note: 'none', recommended: null})];
p.d = () => ({settings: {}});
p.openModal = function (kind, data) { this.modal = Object.assign({kind: kind}, data); };
p.openRules({id: 'x', limits: [row('master', offered), row('agent', {offered: false, chosen: '1h'}), row('research', undefined)]});
const opened = p.modal.limits.map(r => [r.cacheValue, r.cacheOrig]);
p.closeModal = () => {}; p.refresh = () => {}; p.toast = () => {}; p.isDirty = () => true; p.percentError = () => '';
answer = async (m, u, body) => { if (m === 'POST') posts.push(body); return {message: 'ok', limits: [row('master', Object.assign({}, offered, {chosen: '1h'}))]}; };
(async () => {
  p.modal.limits[0].cacheValue = '';
  await p.submitRules(false);
  p.modal.limits[0].cacheValue = '1h';
  await p.submitRules(false);
  const r = p.modal.limits[0];
  await p.applyCache(r);
  p.inputsState = () => p.modal.rule.instructions || '';
  p.pristine = p.inputsState(); p.modal.rule.instructions = 'typed, not saved';
  p.isDirty = () => true;
  const before = p.pristine;
  p.$nextTick = f => f();
  await p.applyCache(r);
  const stays = p.pristine === before;
  p.isDirty = () => false;
  await p.applyCache(r);
  print({stays: stays, follows: p.pristine !== before, texts: texts, opened: opened, calls: posts, after: [r.cacheValue, r.cacheOrig, r.cache.chosen, p.modal.note, p.busy]});
})();"""
        out = subprocess.run(["node", "-", APP], input=HARNESS + script, capture_output=True, text=True, timeout=150)
        self.assertEqual(out.returncode, 0, out.stderr)
        got = json.loads(out.stdout)
        self.assertEqual((got["stays"], got["follows"]), (True, True))
        self.assertEqual(got["texts"], ["In use: host default. Recommended: 1h. r", "In use: 1h. No choice: 1 hour is written where none is set. Recommended: none yet. r",
                                        "no setting (recommended 5m)", "none"])
        self.assertEqual(got["opened"], [["5m", "5m"], ["", ""], ["", ""]])
        self.assertEqual(got["calls"], [{"limits": {"master_cache": None}}] + 4 * [{"limits": {"master_cache": "1h"}}])
        self.assertEqual(got["after"], ["1h", "1h", "1h", "ok", False])

    def test_reopened_at_once(self):
        """A dialog reopened before the refresh ended shows what was saved."""
        script = """
const p = page();
const rows = (master, agent) => [['master', master], ['agent', agent]].map(([role, chosen]) =>
  ({role: role, value: 1, label: role, cache: {offered: true, chosen: chosen}}));
const settings = {settings: {}, providers: [{id: 'x', limits: rows(null, null), instructions: '', low_below_pct: 20, low_below_saved: 20}]};
p.d = () => settings;
p.openModal = function (kind, data) { this.modal = Object.assign({kind: kind}, data); };
p.closeModal = () => {}; p.refresh = () => {}; p.toast = () => {}; p.isDirty = () => true; p.percentError = () => ''; p.$nextTick = f => f();
let server = [null, null];
answer = async (m, u, body) => {
  if (m === 'POST') { const l = body.limits; if ('master_cache' in l) server[0] = l.master_cache; if ('agent_cache' in l) server[1] = l.agent_cache; }
  return {message: 'ok', limits: rows(server[0], server[1])};
};
const open = () => { p.openRules(p.d('providers').providers[0]); return p.modal.limits.map(r => r.cacheValue); };
(async () => {
  const seen = [];
  for (const [master, agent] of [['1h', ''], ['1h', '5m'], ['5m', '1h'], ['', '']]) {
    open();
    p.modal.limits[0].cacheValue = master; p.modal.limits[1].cacheValue = agent;
    await p.submitRules(false);
    seen.push(open());
  }
  p.modal.rule.instructions = 'x'; p.modal.rule.low_below_pct = '';
  await p.submitRules(false);
  open();
  seen.push([p.modal.rule.instructions, p.modal.rule.low_below_pct]);
  await p.applyCache(Object.assign(p.modal.limits[0], {cache: {recommended: '1h'}}));
  seen.push(open());
  print(seen);
})();"""
        out = subprocess.run(["node", "-", APP], input=HARNESS + script, capture_output=True, text=True, timeout=150)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout), [["1h", ""], ["1h", "5m"], ["5m", "1h"], ["", ""], ["x", ""], ["1h", ""]])


def check_dialog():
    """The dialog test as one check of tests/integration/run.py."""
    result = unittest.TestResult()
    unittest.defaultTestLoader.loadTestsFromTestCase(Page).run(result)
    if result.skipped:
        raise itlib.Skip(result.skipped[0][1])
    bad = result.errors + result.failures
    assert not bad, bad[0][1]


CHECKS = [("cache_ttl_dialog", itlib.wrap(check_dialog))]


if __name__ == "__main__":
    unittest.main(argv=sys.argv[:1])
