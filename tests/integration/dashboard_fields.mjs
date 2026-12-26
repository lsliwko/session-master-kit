// Usage: node dashboard_fields.mjs URL. Prints `PASS|FAIL name | detail`; `NOCHROME` when no browser is installed.
import { spawn } from 'node:child_process';
import { existsSync, mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const url = process.argv[2];
const chromePath = ['/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', '/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser'].find(existsSync);
if (!chromePath) { console.log('NOCHROME'); process.exit(0); }
const profile = mkdtempSync(join(tmpdir(), 'smk-fields-'));
const chrome = spawn(chromePath, ['--headless=new', '--use-mock-keychain', '--password-store=basic', '--remote-debugging-port=0', `--user-data-dir=${profile}`, '--no-first-run', '--disable-background-networking', '--disable-gpu', 'about:blank'], { detached: true });
function endChrome() {
  try { process.kill(-chrome.pid, 'SIGKILL'); } catch (_) { try { chrome.kill('SIGKILL'); } catch (_) {} }
  try { rmSync(profile, { recursive: true, force: true }); } catch (_) {}
}
process.on('exit', endChrome);
for (const sig of ['SIGTERM', 'SIGINT', 'SIGHUP']) process.on(sig, () => { endChrome(); process.exit(1); });
const port = await new Promise((resolve) => chrome.stderr.on('data', (d) => { const m = /ws:\/\/127\.0\.0\.1:(\d+)\//.exec(d); if (m) resolve(m[1]); }));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const APP = `Alpine.$data(document.querySelector('[x-data]'))`;
const sockets = [];

async function page() {
  const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, { method: 'PUT' })).json();
  const ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((r) => { ws.onopen = r; });
  sockets.push(ws);
  let seq = 0;
  const pending = new Map(), p = { sent: [] };
  p.send = (method, params = {}) => new Promise((r) => { pending.set(++seq, r); ws.send(JSON.stringify({ id: seq, method, params })); });
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if (m.method === 'Network.requestWillBeSent' && m.params.request.method !== 'GET') p.sent.push(m.params.request.method + ' ' + m.params.request.url.replace(/^.*\/api\/v2/, '') + ' ' + (m.params.request.postData || ''));
    if (m.method === 'Runtime.exceptionThrown') console.log('EXC', (m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text).slice(0, 400));
    if (m.id) pending.get(m.id)(m.result || m.error);
  };
  p.js = async (expression) => { const r = await p.send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true }); if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || expression); return r.result.value; };
  p.wait = async (expression) => { for (let i = 0; i < 400; i++) { if (await p.js(`!!(${expression})`)) return; await sleep(200); } throw new Error('timeout: ' + expression); };
  p.front = () => p.send('Page.bringToFront');
  p.load = async () => { await p.front(); await p.send('Page.navigate', { url }); await sleep(500); await p.wait(`window.Alpine && ${APP}.d('providers') && document.querySelector('#quota-warn')`); await sleep(500); };
  // real typing: the field gets the focus and all of its text is replaced key by key; blur fires `change`
  p.type = async (selector, text, keep = false) => {
    await p.front();
    await p.js(`(() => { const e = document.querySelector(${JSON.stringify(selector)}); const d = e.closest('details'); if (d) d.open = true; e.focus(); e.select(); })()`);
    const key = (name, code) => ['keyDown', 'keyUp'].reduce((done, type) => done.then(() => p.send('Input.dispatchKeyEvent', { type, key: name, code: name, windowsVirtualKeyCode: code })), Promise.resolve());
    await key('Backspace', 8);
    for (const ch of text) { await p.send('Input.dispatchKeyEvent', { type: 'keyDown', key: ch, text: ch }); await p.send('Input.dispatchKeyEvent', { type: 'keyUp', key: ch }); await sleep(20); }
    if (!keep) await p.js('document.activeElement.blur()');
    await sleep(600);
  };
  p.value = (selector) => p.js(`document.querySelector(${JSON.stringify(selector)}).value`);
  p.toasts = () => p.js(`${APP}.toasts.map(t => t.text || t.message || JSON.stringify(t)).join(' / ')`);
  p.clear = async () => { p.sent.splice(0); await p.js(`${APP}.toasts = []`); };
  p.submit = async () => { await p.front(); await p.js(`document.querySelector('#dlg form').requestSubmit()`); await sleep(900); };
  p.error = () => p.js(`${APP}.modal.error`);
  p.dialog = async (open) => { await p.front(); await p.js(`${APP}.${open}`); await sleep(900); };
  p.close = async () => { await p.js(`${APP}.closeModal()`); await sleep(800); };
  await p.send('Runtime.enable'); await p.send('Page.enable'); await p.send('Network.enable');
  await p.send('Emulation.setDeviceMetricsOverride', { width: 390, height: 900, deviceScaleFactor: 1, mobile: false });
  return p;
}

const api = async (path, method = 'GET', body) => (await (await fetch(url + 'api/v2' + path, { method, headers: { 'Content-Type': 'application/json', Origin: url.slice(0, -1) }, body: body && JSON.stringify(body) })).json()).data;
const check = (name, ok, detail = '') => console.log(`${ok ? 'PASS' : 'FAIL'} ${name} | ${ok ? '' : detail}`);
const settings = async () => (await api('/panels?ids=providers')).panels.providers.data.settings;
const PC = `${APP}.catalog().find(p => p.id === 'claude')`;
async function group(name, run) { try { await run(); } catch (e) { check(name, false, e.message.split('\n')[0]); } }

try {
  const a = await page(), b = await page();
  await a.load();
  await group('P03 thresholds', async () => {
    const before = (await settings()).quota_thresholds;
    for (const text of ['', 'abc', '101', '-1', '12.55']) {
      await a.clear();
      await a.type('#quota-warn', text);
      const now = (await settings()).quota_thresholds.warn_below_pct;
      check(`P03 P10 warn "${text}" keeps the saved value`, now === before.warn_below_pct && Number(await a.value('#quota-warn')) === now, `${now} / ${await a.value('#quota-warn')}`);
      if (text === '12.55') check('the page refuses two decimals in its own words', /enter a number from 0 to 100 in steps of 0\.1\./.test(await a.toasts()) && !a.sent.length, await a.toasts() + a.sent.join());
      if (text === '101') check('P10 the message names the field and the range', /Warn below % was not saved: enter a number from 0 to 100/.test(await a.toasts()), await a.toasts());
    }
  });
  await group('P04 pair', async () => {
    await a.type('#quota-warn', '95'); await a.type('#quota-skip', '90');
    await a.clear();
    await a.type('#quota-warn', '10');
    const now = (await settings()).quota_thresholds;
    check('P04 a warn value below skip is refused and the field shows the saved one', now.warn_below_pct === 95 && await a.value('#quota-warn') === '95' && /Skip below/.test(await a.toasts()), JSON.stringify(now) + await a.value('#quota-warn'));
  });
  await group('P11 unreachable', async () => {
    const offline = (on) => a.send('Network.emulateNetworkConditions', { offline: on, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
    const asked = async () => { for (let i = 0; i < 40 && !await a.js(`!!${APP}.saveFail`); i++) await sleep(250); return a.js(`${APP}.saveFail?.text || ''`); };
    const press = async (text) => { await a.js(`[...document.querySelectorAll('[x-show=saveFail] button')].find(b => b.textContent === '${text}').click()`); await sleep(900); };
    await a.clear();
    await offline(true);
    await a.type('#quota-warn', '96');
    let text = await asked();
    check('P11 after three tries the page asks and the typed value stays', /Saving failed after 3 tries/.test(text) && await a.value('#quota-warn') === '96', text + await a.value('#quota-warn'));
    await press('Dismiss');
    check('P11 the field shows the saved value when the server is not reached', await a.value('#quota-warn') === '95' && /not saved/.test(await a.toasts()), await a.value('#quota-warn') + await a.toasts());
    await a.type('#quota-warn', '96');
    text = await asked();
    await offline(false);
    await press('Try again');
    check('P11 Try again saves the typed value', (await settings()).quota_thresholds.warn_below_pct === 96 && await a.value('#quota-warn') === '96', text + await a.value('#quota-warn'));
  });
  await group('P09 typed text', async () => {
    await a.type('#quota-warn', '97', true);
    await a.js(`(async () => { const s = ${APP}.d('providers').settings; s.quota_thresholds = { ...s.quota_thresholds, warn_below_pct: 99 }; })()`);
    await sleep(300);
    check('P09 a refresh keeps the typed text', await a.value('#quota-warn') === '97', await a.value('#quota-warn'));
    await a.js('document.activeElement.blur()'); await sleep(800);
    await a.js(`(() => { const s = ${APP}.d('providers').settings; s.quota_thresholds = { ...s.quota_thresholds, warn_below_pct: 93 }; })()`);
    await sleep(300);
    check('after a save the field follows changes again', await a.value('#quota-warn') === '93', await a.value('#quota-warn'));
    await a.type('#quota-skip', '7', true);
    await a.js(`(() => { const s = ${APP}.d('providers').settings; s.quota_thresholds = { ...s.quota_thresholds, block_below_pct: 8 }; })()`);
    await sleep(300);
    check('P09 a refresh keeps the typed Skip text', await a.value('#quota-skip') === '7', await a.value('#quota-skip'));
    await a.js('document.activeElement.blur()'); await sleep(800);
  });
  await group('P07 two pages', async () => {
    await a.load(); await b.load();
    await a.type('#quota-warn', '98');
    await b.type('#quota-skip', '10');
    const now = (await settings()).quota_thresholds;
    check('P07 a stale page does not write the other threshold back', now.warn_below_pct === 98 && now.block_below_pct === 10, JSON.stringify(now));
  });
  await group('P02 delegation', async () => {
    await api('/settings', 'PATCH', { delegation_instructions: 'keep me' });
    await a.load();
    await a.clear();
    for (const modifiers of [4, 2]) {
      await a.js(`(() => { const e = document.querySelector('#delegation-text'); e.closest('details').open = true; e.focus(); })()`);
      await a.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, modifiers });
      await a.send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, modifiers });
      await sleep(600);
    }
    check('P02 Cmd or Ctrl + Enter in an unchanged box sends nothing', !a.sent.length && (await settings()).delegation_instructions === 'keep me', a.sent.join());
    await a.type('#delegation-text', 'new text', true);
    await a.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, modifiers: 4 });
    await sleep(800);
    check('P02 a changed box is still saved by Cmd + Enter', (await settings()).delegation_instructions === 'new text', a.sent.join());
    await a.type('#delegation-text', 'unsaved', true);
    await a.send('Network.emulateNetworkConditions', { offline: true, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
    for (const modifiers of [4, 2]) {
      await a.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, modifiers });
      await sleep(900);
      check(`a refused ${modifiers === 4 ? 'Cmd' : 'Ctrl'} + Enter keeps the typed text`, await a.value('#delegation-text') === 'unsaved', await a.value('#delegation-text'));
    }
    await a.send('Network.emulateNetworkConditions', { offline: false, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
    await a.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, modifiers: 4 });
    await sleep(900);	// saved: typed text left in the box would hold up the next reload
  });
  await group('P01 P20 P21 context limits', async () => {
    await a.load();
    await a.dialog(`openRules(${PC})`);
    await a.type('#limit-master', '0');
    await a.js(`document.querySelector('#dlg .modal-body').scrollTop = 0`);
    await a.submit();
    const seen = await a.js(`(() => { const e = [...document.querySelectorAll('#dlg .alert-danger')].find(x => x.offsetParent); if (!e) return 'none'; const r = e.getBoundingClientRect(); return document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === e ? e.textContent : 'hidden: ' + e.textContent; })()`);
    check('P01 P20 the refusal of a context limit is on screen with the range', /^The master limit must be a whole number of tokens from 20,000 to/.test(seen), seen);
    await a.close();
  });
  await group('P12 P13 P14 low below', async () => {
    await a.dialog(`openRules(${PC})`);
    await a.type('#rule-low', '101'); await a.clear(); await a.submit();
    check('P14 Low below out of range gets our own words', await a.error() === 'Low below (%) must be a number from 0 to 100.' && !a.sent.length, await a.error() + a.sent.join());
    await a.type('#rule-low', '30'); await a.submit();
    check('P12 Low below without instructions is refused', /no effect without low-reserve instructions/.test(await a.error()), await a.error());
    await a.close();
    await a.dialog(`openRules(Object.assign({}, ${PC}, { low_below_pct: null, low_below_saved: 30 }))`);
    check('P13 a saved value without effect is shown', await a.value('#rule-low') === '30', await a.value('#rule-low'));
    await a.type('#rule-low', ''); await a.clear(); await a.submit();
    check('P13 clearing it is sent', a.sent.some((r) => r.includes('"low_below_pct":null')), a.sent.join());
    await a.dialog(`openRules(Object.assign({}, ${PC}, { low_below_pct: 25, low_below_saved: null }))`);
    check('the dialog shows the value in effect', await a.value('#rule-low') === '25', await a.value('#rule-low'));
    await a.type('#rule-low', '101');
    await a.js(`${APP}.submitRules(true)`); await sleep(900);
    check('Clear limits works with an invalid Low below typed', !(await a.js(`${APP}.modal.kind`)), await a.error());
  });
  await group('P05 P14 P15 P22 quota', async () => {
    await a.load();
    await a.dialog(`openQuota(Object.assign({}, ${PC}, { quota: { remaining_pct: 98.6, resets_at: '2020-01-01T10:00:00Z' } }))`);
    check('P22 a past reset time is not prefilled', await a.value('#quota-resets') === '', await a.value('#quota-resets'));
    await a.clear(); await a.submit();
    check('P05 the probed 98.6 saves unchanged', a.sent.some((r) => r.startsWith('PUT') && r.includes('98.6')), a.sent.join() + await a.error());
    await sleep(600);
    for (const [text, name] of [['', 'P15 empty'], ['101', 'P14 101']]) {
      await a.dialog(`openQuota(${PC})`);
      await a.type('#quota-remaining', text); await a.clear(); await a.submit();
      check(`${name} remaining is refused in plain words`, await a.error() === 'Remaining % must be a number from 0 to 100.' && !a.sent.length, await a.error() + a.sent.join());
      await a.close();
    }
    await a.dialog(`openQuota(${PC})`);
    await a.type('#quota-remaining', '50'); await a.type('#quota-resets', '12'); await a.clear(); await a.submit();
    check('a half entered reset time is refused', await a.error() === 'Resets at: enter a full date and time, or leave it empty.' && !a.sent.length, await a.error() + a.sent.join());
    await a.close();
    await a.dialog(`openQuota(${PC})`);
    await a.js(`(() => { ${APP}.modal.quota.resets_at = '2020-01-01T10:00'; })()`);
    await a.submit();
    check('P22 a past reset time is refused', /in the past/.test(await a.error()), await a.error());
    await a.close();
  });
  await group('P14 P16 tiers', async () => {
    await a.dialog(`openTiers(${PC})`);
    await a.type('#tier-mid', ''); await a.clear(); await a.submit();
    check('P14 P16 an empty model gets our own words', /use 1 to 120 letters/.test(await a.error()), await a.error());
    await a.close();
  });
  await group('P17 P18 P19 task loop', async () => {
    await a.load();
    const amount = '[data-nudge="task:review"] input[type=number]';
    const openLoop = async (p) => { await p.front(); await p.wait(`document.querySelector('${amount}')`); await sleep(300); };
    const save = async (p) => { await p.front(); await p.js(`document.querySelector('[data-panel="task-loop"] form').requestSubmit()`); await sleep(1500); };
    const loopError = (p) => p.js(`${APP}.loop.errors.rows || ''`);
    await openLoop(a);
    check('P18 the field names its range', /^From \d+ to 9007199254740991 seconds$/.test(await a.js(`document.querySelector('${amount}').title`)), await a.js(`document.querySelector('${amount}').title`));
    await a.type(amount, '1e3');
    check('P19 a number typed key by key stays whole', await a.value(amount) === '1e3', await a.value(amount));
    await a.type(amount, '1e300'); await a.clear(); await save(a);
    check('P17 a huge interval names the row and the highest value', /Weekly review: Too long: use at most 9007199254740991 seconds/.test(await loopError(a)) && !a.sent.length, await loopError(a));
    await a.js(`${APP}.cancelLoop()`);	// unsaved rows would hold up the reload
    await a.load(); await b.load();
    await openLoop(a); await openLoop(b);
    await a.type(amount, '200'); await save(a);
    await b.front(); await b.js(`document.querySelector('[data-nudge="task:review"] input[type=checkbox]').click()`);
    await save(b);
    const row = (await api('/task-loop/nudges')).rows.find((r) => r.id === 'task:review');
    check('P06 two pages changing different fields of one row both win', row.seconds === 720000 && row.enabled === false, `${row.seconds} ${row.enabled} ${await loopError(b)}`);
  });
  await group('layout merge', async () => {
    await a.load();
    const merge = (latest, seen, mine) => a.js(`mergeLayout(${JSON.stringify(latest)}, ${JSON.stringify(seen)}, ${JSON.stringify(mine)})`);
    check('a key this page did not touch keeps the other page\'s value', (await merge({ a: 2 }, { a: 1 }, { a: 1 })).a === 2);
    const hidden = (await merge({ hidden: ['x'] }, { hidden: [] }, { hidden: ['y'] })).hidden;
    check('panels hidden by either page stay hidden', hidden.includes('x') && hidden.includes('y'), hidden.join());
    const opts = (await merge({ opts: { t: { h: 1 } } }, { opts: {} }, { opts: { t: { w: 2 } } })).opts;
    check('different options of two pages both stay', opts.t.h === 1 && opts.t.w === 2, JSON.stringify(opts));
    await a.js(`${APP}.toggleHidden('sqlite')`); await sleep(300);
    const before = await a.js(`${APP}.layout.hidden.includes('sqlite')`);
    await a.js(`${APP}.toggleHidden('sqlite')`); await sleep(300);
    const after = await a.js(`${APP}.layout.hidden.includes('sqlite')`);
    check('hide then show again in one page stays shown', before !== after, `${before} ${after}`);
  });
  await group('task dialogs', async () => {
    await a.load();
    const task = (await api('/panels?ids=tasks')).panels.tasks.data.open.find((t) => t.title.startsWith('L'.repeat(50)));
    await a.dialog(`editTask(${task.id})`);
    await a.type('#dlg input[required]', 'L'.repeat(250));
    await a.submit();
    const saved = await api('/tasks/' + task.id);
    check('a saved 271 character title can be shortened to 250 in the dialog', saved.title === 'L'.repeat(250), `${saved.title.length} ${await a.js(`${APP}.modal.error || ''`)}`);
    await a.dialog(`editTask(${task.id})`);
    await a.type('#dlg input[required]', 'L'.repeat(260)); await a.submit();
    check('a longer title gets the message of the server', /title must be at most 250/.test(await a.error()), await a.error());
    await a.close();
    await a.dialog(`openTaskBlock({ id: ${task.id} })`);
    await a.js(`${APP}.modal.choice = 'new'`); await sleep(400);
    const limit = await a.js(`document.querySelector('#block-question-title').maxLength`);
    check('the block dialog takes the question title limit of the server', limit === 120, String(limit));
    await a.close();
  });
  await group('P08 layout', async () => {
    await a.load(); await b.load();
    await a.js(`(() => { ${APP}.toggleHidden ? ${APP}.toggleHidden('activities') : null; })()`);
    await sleep(300);
    await b.front(); await b.js(`${APP}.setOpt('tasks', 'height', 'large')`);
    await b.js(`${APP}.toggleHidden('sqlite')`);
    await sleep(900);
    await a.load();
    const layout = await a.js(`JSON.stringify(${APP}.layout)`), parsed = JSON.parse(layout);
    check('P08 both pages keep their layout change', parsed.hidden.includes('activities') && parsed.hidden.includes('sqlite') && parsed.opts?.tasks?.height === 'large', layout);
  });
} catch (e) {
  console.log('FAIL browser run | ' + e.message);
} finally {
  sockets.forEach((s) => s.close());
  const gone = new Promise((r) => chrome.once('exit', r));
  try { process.kill(-chrome.pid, 'SIGKILL'); } catch (_) { chrome.kill('SIGKILL'); }
  await gone;
  try { rmSync(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 }); } catch (_) {}
  process.exit(0);
}
