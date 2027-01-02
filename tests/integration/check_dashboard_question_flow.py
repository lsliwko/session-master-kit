"""One question through every state in the real Questions panel: its button and place after each step, then search order,
last search order and bookmarks only.

Headless Chrome is driven by a small Node script that evaluates the JavaScript sent to it; the steps are in Python.
Skips without Node, Chrome or the CDN libraries of the page."""
import json
import os
import select
import shutil
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dash_lib as D  # noqa: E402

DRIVER = r"""
// Usage: node driver.mjs URL. Reads one JSON string of JavaScript per line, prints one JSON line with its value.
import { spawn } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createInterface } from 'node:readline';

const chromePath = ['/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', '/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser'].find(existsSync);
if (!chromePath) { console.log('NOCHROME'); process.exit(0); }
const sleep = ms => new Promise(r => setTimeout(r, ms));
const profile = mkdtempSync(join(tmpdir(), 'smk-browser-'));
const chrome = spawn(chromePath, ['--headless=new', '--use-mock-keychain', '--password-store=basic', '--remote-debugging-port=0', `--user-data-dir=${profile}`, '--no-first-run', '--disable-background-networking', '--disable-gpu', '--window-size=1280,900', 'about:blank'], { stdio: 'ignore', detached: true });
console.log(`CHROME ${chrome.pid} ${profile}`);
const cleanup = () => {
  try { process.kill(-chrome.pid, 'SIGKILL'); } catch (_) {}
  try { rmSync(profile, { recursive: true, force: true, maxRetries: 5 }); } catch (_) {}
};
for (const sig of ['SIGTERM', 'SIGINT', 'SIGHUP']) process.on(sig, () => { cleanup(); process.exit(1); });
let ws, seq = 0;
const pending = new Map();
const send = (method, params = {}) => new Promise(r => { pending.set(++seq, r); ws.send(JSON.stringify({ id: seq, method, params })); });
try {
  let target;
  for (const end = Date.now() + 30000; !target && chrome.exitCode === null && Date.now() < end;) {
    await sleep(200);
    try {
      const port = Number(readFileSync(join(profile, 'DevToolsActivePort'), 'utf8').split('\n')[0]);
      if (port) target = (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find(t => t.type === 'page');
    } catch (_) {}
  }
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise(r => ws.addEventListener('open', r));
  ws.addEventListener('message', ev => {
    const m = JSON.parse(ev.data);
    if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
  });
  await send('Page.enable');
  await send('Page.navigate', { url: process.argv[2] });
  for await (const line of createInterface({ input: process.stdin })) {
    const asked = JSON.parse(line);	// JavaScript to evaluate, or {method, params} of the browser itself
    if (asked.method) { await send(asked.method, asked.params); console.log(JSON.stringify({ value: null })); continue; }
    const out = await send('Runtime.evaluate', { expression: asked, awaitPromise: true, returnByValue: true });
    const failed = out.result?.exceptionDetails;
    console.log(JSON.stringify(failed ? { error: failed.exception?.description || failed.text } : { value: out.result?.result?.value ?? null }));
  }
} finally {
  try { process.kill(-chrome.pid, 'SIGKILL'); } catch (_) {}
  await sleep(500);
  rmSync(profile, { recursive: true, force: true, maxRetries: 5 });
  process.exit(0);
}
"""

VIEW = "Alpine.$data(document.body)"
PANEL = """document.querySelector('[data-panel="questions"]')"""
# The listed rows as the user sees them: number, button text and colour, and whether "Needs your choice" shows.
ROWS = f"""[...{PANEL}.querySelectorAll('.list-group-item')].filter(e => e.offsetParent !== null && e.querySelector('a.fw-bold')).map(e => {{
  const b = e.querySelector('.question-state button');
  return [Number(e.querySelector('a.fw-bold').textContent.trim().split(' ')[0].slice(1)), b?.innerText.trim(),
    ['btn-success', 'btn-primary', 'btn-yellow', 'btn-outline-secondary'].find(c => b?.classList.contains(c)), e.innerText.includes('Needs your choice')];
}})"""

GREEN = ["Answered", "btn-success", False]
BLUE_READ = ["Answered", "btn-primary", False]
WAITING = ["Waiting for master", "btn-yellow", False]
HANDLED = ["Handled", "btn-outline-secondary", False]


class Page:
	def __init__(self, process):
		self.process = process
		self.output = bytearray()

	def read(self, what, seconds=30):
		fd = self.process.stdout.fileno()
		end = time.monotonic() + seconds
		while b"\n" not in self.output:
			left = end - time.monotonic()
			assert left > 0 and select.select([fd], [], [], left)[0], f"browser timed out while {what}"
			data = os.read(fd, 65536)
			assert data, f"browser driver closed while {what}"
			self.output.extend(data)
		line, _, self.output = self.output.partition(b"\n")
		return line

	def js(self, expression, what=None, seconds=30):
		self.process.stdin.write((json.dumps(expression) + "\n").encode())
		self.process.stdin.flush()
		answer = json.loads(self.read(what or f"evaluating {str(expression)[:120]}", seconds))
		assert "error" not in answer, answer["error"]
		return answer["value"]

	def resize(self, width, height):
		"""Show the page on a screen of this size."""
		self.js({"method": "Emulation.setDeviceMetricsOverride", "params": {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False}})

	def wait(self, what, expression, expected, seconds=30):
		"""Poll EXPRESSION until it gives EXPECTED."""
		end = time.monotonic() + seconds
		while True:
			value = self.js(expression, what, max(0, end - time.monotonic()))
			if value == expected:
				return
			left = end - time.monotonic()
			assert left > 0, f"{what}: expected {expected}, got {value}"
			time.sleep(min(0.2, left))


def _walk(page, f):
	page.wait("page ready", f"!!window.Alpine && !!{VIEW}.panels && !!{PANEL}", True)

	def ask(text):
		return int(f.ask(text, "home")[1].splitlines()[-1].split()[0].lstrip("Q"))

	def master(*args):
		time.sleep(1.1)	# status times have whole seconds
		code, out = f.cli(*args)
		assert code == 0, out

	def user(n, action, body):
		time.sleep(1.1)
		page.js(f"api('POST', '/questions/{n}/{action}', {json.dumps(body)}).then(() => true)")

	def send_paused():
		"""Hold the write and then the refresh so each stage can be seen."""
		page.js("""(() => { const send = window.api, write = new Promise(r => window.write = r), read = new Promise(r => window.read = r);
		    window.api = async (m, ...args) => { await (m === 'POST' ? write : read); return send(m, ...args); };
		    window.resume = () => { window.api = send; window.read(); };
		    document.querySelector('#dlg.show .modal-footer .btn-primary').click(); })()""")

	before = ask("Walk neighbour read")
	time.sleep(1.1)
	page.js(f"""new Promise(ready => {{ document.querySelector('#dlg').addEventListener('shown.bs.modal', () => ready(true), {{once:true}});
	    {VIEW}.openModal('addQuestion', {{answer: 'Walk question', project: 'home', topic: ''}}); }})""")
	send_paused()
	page.wait("asking before a number is assigned", "document.querySelector('#dlg.show .modal-header').innerText.includes('Waiting for master')", True)
	page.js("window.write()")
	own = f"{ROWS}.find(r => r[0] > {before})"
	page.wait("own question listed", f"!{VIEW}.modal.kind && {own}?.slice(1)", WAITING)
	walked = page.js(f"{own}[0]")
	page.js("window.resume()")
	time.sleep(1.1)
	waiting = ask("Walk neighbour waiting")
	ids = [before, walked, waiting]

	def neighbour_replies():
		master("q-reply", str(before), "Done.")
		master("q-read", str(before))

	def check(step, order, button):
		"""The three rows in ORDER, the walked one with BUTTON."""
		page.js(f"{VIEW}.refresh()")
		mine = f"{ROWS}.filter(r => {json.dumps(ids)}.includes(r[0]))"
		page.wait(step + " place", f"{mine}.map(r => r[0])", order)
		if walked in order:
			page.wait(step + " button", f"{mine}.find(r => r[0] === {walked}).slice(1)", button)

	def close_window(step):	# a click during the fade-in is ignored: click until the window is gone
		page.wait(step + " closed", "(document.querySelector('.modal.show .btn-close')?.click(), !document.querySelector('.modal.show, .modal-backdrop'))", True)

	def open_it(step, order=None):
		time.sleep(1.1)
		if order:	# with every later read of the lists held back, the page alone moves the row
			page.js("(() => { const held = window.heldApi = window.api, gate = new Promise(go => { window.openGate = go; }); window.api = (m, path, ...rest) => m === 'GET' && !(path.startsWith('/questions/') && path.split('/').length === 3) "
			        "? gate.then(() => held(m, path, ...rest)) : held(m, path, ...rest); return true; })()")
		page.js(f"[...{PANEL}.querySelectorAll('a.fw-bold')].find(a => a.textContent.trim().startsWith('Q{walked} ')).click()")
		page.wait(step + " window", f"{VIEW}.modal.kind", "question")
		page.wait(step + " receipt", f"{VIEW}.questionRow({walked})?.read", True)
		if order:
			page.wait(step + " place at once", f"{ROWS}.filter(r => {json.dumps(ids)}.includes(r[0])).map(r => r[0])", order)
			page.js("(() => { window.api = window.heldApi; window.openGate(); return true; })()")
		close_window(step)

	neighbour_replies()
	check("start", [waiting, walked, before], WAITING)
	master("q-reply", str(walked), "Here it is.")
	check("reply", [walked, waiting, before], GREEN)
	user(before, "followup", {"text": "Again"})	# the master can reply only after it
	neighbour_replies()
	check("neighbour replied again", [walked, waiting, before], GREEN)
	open_it("open", [waiting, before, walked])
	check("open", [waiting, before, walked], BLUE_READ)
	user(walked, "followup", {"text": "More"})
	check("user writes", [walked, waiting, before], WAITING)
	master("q-reply", str(walked), "--ask", "Which? (a) one (b) two")
	check("asked to choose", [walked, waiting, before], ["Answered", "btn-success", True])
	open_it("open the choice")
	check("choice read", [walked, waiting, before], ["Answer", "btn-primary", True])
	_open(page, walked)
	before_count = page.js(f"{VIEW}.overview().questions")
	page.js("""[...document.querySelectorAll('#dlg.show button')].find(b => b.innerText.trim() === '(a) one').click()""")
	page.wait("proposal ready", "!document.querySelector('#dlg.show .modal-footer .btn-primary').disabled", True)
	page.js(f"{VIEW}.layout.opts.questions = {{...{VIEW}.layout.opts.questions, limit: 1}}; true")
	send_paused()
	button = f"{ROWS}.find(r => r[0] === {walked})?.slice(1)"
	page.wait("sending", f"[{button}, {STATE}, {VIEW}.overview().questions]", [WAITING, [WAITING[0], True, False], before_count - 1])
	page.js("window.write()")
	page.wait("saved before refresh", f"!{VIEW}.modal.answer", True)
	page.wait("saved", f"[{button}, {STATE}]", [WAITING, [WAITING[0], True, False]])
	page.js("window.resume()")
	page.wait("answer received", f"{VIEW}.modal.question.turn", "master")
	page.wait("still listed beyond limit", button, WAITING)
	page.js("window.oldPage = true")
	page.js({"method": "Page.reload", "params": {}})
	page.wait("reload", f"!window.oldPage && !!window.Alpine && !!document.querySelector('#dlg.show .question-header') && {VIEW}.modal.question?.id", walked, 150)
	page.wait("restored", f"[{button}, {STATE}]", [WAITING, [WAITING[0], True, False]])
	check("answer", [walked, waiting, before], WAITING)
	master("q-handled", str(walked))
	check("handled", [waiting, walked, before], HANDLED)
	page.wait("handled without a message", STATE, ["Handled", False, False])
	close_window("handled")
	master("q-reply", str(walked), "Noted.")
	check("reply again", [walked, waiting, before], GREEN)
	user(walked, "close", {})
	check("close", [waiting, before], None)
	page.js(f"{VIEW}.showClosed = true")
	page.wait("closed only", f"{ROWS}.filter(r => r[0] === {walked}).map(r => r[1])", ["Closed"])
	page.js(f"{VIEW}.showClosed = false")
	master("q-reopen", str(walked))
	check("reopen", [walked, waiting, before], ["Answer", "btn-primary", False])

	numbers = f"{ROWS}.map(r => r[0])"
	page.js(f"(async () => {{ const v = {VIEW}; v.openQuestionSearch(); v.modal.query = 'Walk neighbour waiting question read'; await v.searchQuestions(); return true; }})()")
	found = page.js(f"{VIEW}.questionSearch.items.map(q => q.id)")
	assert set(ids) <= set(found), "search finds %s" % found
	close_window("search")
	page.wait("search order", numbers, found)
	last = f"""[...{PANEL}.querySelectorAll('label')].find(e => e.innerText.trim() === 'Last search').querySelector('input')"""
	page.js(f"{last}.click()")
	page.wait("normal list again", f"{numbers}.filter(n => {json.dumps(ids)}.includes(n))", [walked, waiting, before])
	page.js(f"{last}.click()")
	page.wait("last search order", numbers, found)
	page.js(f"{last}.click()")
	page.js(f"api('PATCH', '/questions/{before}/bookmark', {{bookmarked: true}}).then(() => {VIEW}.refresh())")
	page.js(f"""[...{PANEL}.querySelectorAll('label')].find(e => e.innerText.trim() === 'Bookmarks only').querySelector('input').click()""")
	page.wait("bookmarks only", numbers, [before])
	page.js(f"[...{PANEL}.querySelectorAll('button')].find(b => b.innerText.trim() === 'Search logs').click()")
	page.wait("log window", f"!!{VIEW}.modal.logs", True)
	page.js(f"{VIEW}.editQuestionSearch('noted')")
	page.wait("log hits", f"document.querySelector('#dlg.show .list-group-item a')?.innerText.startsWith('Q{walked} ')", True)
	page.js("document.querySelector('#dlg .list-group-item a').click()")
	page.wait("open from logs", f"{VIEW}.modal.question?.id", walked)
	close_window("logs")


BODY = "document.querySelector('#dlg.show .question-body')"
SHOWN = f"[...document.querySelectorAll('#dlg.show .question-message .md')].map(e => e.textContent.trim().split(' ')[0])"
AT_END = f"(b => b.scrollHeight > b.clientHeight && b.scrollHeight - b.scrollTop - b.clientHeight < 3)({BODY})"
EARLIER = f"[...{BODY}.querySelectorAll('[role=log] > button')].filter(b => b.offsetParent).map(b => b.textContent.trim())"
# the dialog header: its state label and whether it is the yellow one
STATE = """(h => [h.querySelector('.question-row > span.small').textContent.trim(), h.querySelector('.question-row > span.small').classList.contains('bg-yellow-lt'),
  h.innerText.includes('not handled')])(document.querySelector('#dlg.show .question-header'))"""
BUTTONS = """[...document.querySelectorAll('#dlg.show .modal-footer button')].filter(b => b.offsetParent).map(b => b.textContent.trim())"""


def _open(page, n):
	page.js(f"{VIEW}.openQuestion({n}).then(() => true)")
	page.wait("Q%d window" % n, f"!!document.querySelector('#dlg.show .question-message') && {VIEW}.modal.question.id", n)
	time.sleep(0.5)


def _close(page):
	page.wait("window closed", "(document.querySelector('.modal.show .btn-close')?.click(), !document.querySelector('.modal.show, .modal-backdrop'))", True)


def _send(page, text):
	"""Type TEXT into the write box of the open dialog and press its send button."""
	page.js(f"(t => {{ t.value = {json.dumps(text)}; t.dispatchEvent(new Event('input')); return true; }})(document.querySelector('#dlg.show textarea[aria-label=Message]'))")
	page.wait("send ready", "!document.querySelector('#dlg.show .modal-footer .btn-primary').disabled", True)
	page.js("(document.querySelector('#dlg.show .modal-footer .btn-primary').click(), true)")


def _master_question(page, f):
	"""A question of the master: answered, followed up from the dialog, replied to."""
	def cli(*args):
		code, out = f.cli(*args)
		assert code == 0, out
		return out

	def row(n):
		return f"{ROWS}.filter(r => r[0] === {n}).map(r => r.slice(1, 3))"

	def refresh():
		page.js(f"{VIEW}.refresh()")

	n = int(cli("q-add", "Walk own question\nFirst\nSecond\nThird\nFourth\n(a) left\n(b) right", "--title", "Walk own", "--default", "a", "--project", "home").split("Q")[1].split()[0].rstrip(":,."))
	refresh()
	choose = f"document.querySelector('#question-preview-{n} ~ .question-preview-options button')"
	page.wait("proposal in the row", f"!!{choose}?.offsetWidth", True)
	page.js(f"""new Promise(ready => {{ document.querySelector('#dlg').addEventListener('shown.bs.modal', () => ready(true), {{once:true}});
	    {choose}.click(); }})""")
	page.wait("row proposal fills the dialog", f"!!{VIEW}.modal.answer && !!document.querySelector('#dlg.show .modal-footer .btn-primary')", True)
	page.js("document.querySelector('#dlg.show .modal-footer .btn-primary').click()")
	page.wait("first answer saved", f"!{VIEW}.modal.kind", True)
	refresh()
	page.wait("answered, not handled", row(n), [WAITING[:2]])
	page.wait("no badge in the list", f"{PANEL}.innerText.includes('not handled')", False)
	_open(page, n)
	page.wait("yellow in the dialog", STATE, ["Waiting for master", True, False])
	_close(page)
	cli("q-handled", str(n))
	refresh()
	page.wait("handled before a reply", row(n), [HANDLED[:2]])
	cli("q-done", str(n), "noted")
	refresh()
	page.wait("closed by the master", row(n), [])
	_open(page, n)
	page.wait("write box of a closed master question", "!!document.querySelector('#dlg.show textarea[aria-label=Message]')?.offsetParent", True)
	# Intercept the response after the real write commits.
	results = []
	for fault, theme, message in (("delay", "light", "Why that?"), ("network", "dark", "What else?"), ("503", "dark", "Any details?")):
		page.js(f"{VIEW}.toasts.filter(t => t.text === 'Q{n} saved').forEach(t => {VIEW}.dismissToast(t.id))")
		page.js(f"""(() => {{ const fetch = window.fetch, fault = '{fault}';
			const held = new Promise(r => window.releaseQuestionReply = r);
			document.documentElement.dataset.bsTheme = '{theme}';
			window.questionCommitted = false;
			window.fetch = async (url, init) => {{
				const reply = await fetch(url, init);
				if (init?.method !== 'POST' || !url.endsWith('/questions/{n}/followup')) return reply;
				window.fetch = fetch;
				window.questionCommitted = reply.ok;
				if (fault === 'network') {{
					window.fetch = (url, init) => {{
						if (init?.method !== 'GET' || !url.endsWith('/questions/{n}')) return fetch(url, init);
						window.fetch = fetch;
						return Promise.reject(new TypeError('Connection closed'));
					}};
					throw new TypeError('Connection closed');
				}}
				if (fault === '503') return new Response(JSON.stringify({{error: {{code: 'unavailable'}}}}), {{status: 503}});
				await held;
				return reply;
			}}; }})()""")
		_send(page, message)
		page.wait("follow-up committed", "window.questionCommitted", True, 20)
		if fault != "delay":
			page.wait("failed reply settled", f"!{VIEW}.busy", True, 20)
		page.js(f"{VIEW}.refreshQuestion(true)")
		results.append(page.js(f"""(() => {{ const v = {VIEW}; return [v.modal.answer, v.modal.error,
			v.modal.question.messages.filter(m => m.side === 'author' && m.text === {json.dumps(message)}).length,
			v.toasts.some(t => t.kind === 'success' && t.text === 'Q{n} saved')]; }})()"""))
		page.js(f"{VIEW}.sendQuestion()")  # A repeated send cannot add another copy.
		page.js("window.releaseQuestionReply()")
		page.wait("send settled", f"!{VIEW}.busy", True, 20)
		page.wait("one saved copy", f"{VIEW}.modal.question.messages.filter(m => m.text === {json.dumps(message)}).length", 1, 10)
	page.js(f"document.documentElement.dataset.bsTheme = {VIEW}.theme")
	assert results == [["", "", 1, True]] * 3, f"delayed and lost reply: {results}"
	page.wait("waiting after the follow-up", STATE, ["Waiting for master", True, False])
	edit = "(t => { t.value = %s; t.dispatchEvent(new Event('input')); })(document.querySelector('#dlg.show textarea[aria-label=Message]'))"
	page.js(edit % json.dumps("My next draft"))
	cli("q-reply", str(n), "Because it is shorter.")
	page.js(f"{VIEW}.refreshQuestion(true)")
	page.wait("master reply keeps the draft", f"{VIEW}.modal.answer", "My next draft", 10)
	hold_followup = f"""(() => {{ const fetch = window.fetch;
		window.questionSends = [];
		window.releaseStaleSend = null;
		window.fetch = async (url, init) => {{
			if (init?.method !== 'POST' || !url.endsWith('/questions/{n}/followup')) return fetch(url, init);
			if (!window.questionSends.length) await new Promise(r => window.releaseStaleSend = r);
			const reply = await fetch(url, init);
			window.questionSends.push(reply.ok ? 'saved' : reply.status);
			if (reply.ok) window.fetch = fetch;
			return reply;
		}}; }})()"""
	page.js(hold_followup)
	page.js("(document.querySelector('#dlg.show .modal-footer .btn-primary').click(), true)")
	page.wait("draft sends without being edited", "!!window.releaseStaleSend", True, 10)
	cli("q-write", str(n), "--no-answer-needed", "The details changed while you were typing.")
	page.js("window.releaseStaleSend()")
	page.wait("one retry after a stale revision", "window.questionSends", [409, "saved"], 20)
	page.wait("the original draft is saved once", f"[{VIEW}.modal.answer, {VIEW}.modal.question.messages.filter(m => m.text === 'My next draft').length]", ["", 1], 20)
	note = "New question above. Press Send again to send your text as your answer."
	offer = "Draft before offered choices"
	page.js(edit % json.dumps(offer))
	page.js(hold_followup)
	page.js("(document.querySelector('#dlg.show .modal-footer .btn-primary').click(), true)")
	page.wait("follow-up reaches the wire before the offer", "!!window.releaseStaleSend", True, 10)
	cli("q-reply", str(n), "Choose a format:\n(a) Brief\n(b) Detailed")
	page.js("window.releaseStaleSend()")
	page.wait("offered choices block an automatic retry",
	          f"[{VIEW}.modal.question.open, {VIEW}.modal.error, {VIEW}.modal.answer, window.questionSends]",
	          [False, note, offer, [409]], 20)
	page.js(f"{VIEW}.sendQuestion()")
	page.wait("confirmation sends the original follow-up", "window.questionSends", [409, "saved"], 20)
	page.wait("confirmed follow-up clears the draft", f"{VIEW}.modal.answer", "", 20)
	page.js(edit % json.dumps("A draft for the prior question"))
	cli("q-reply", str(n), "--ask", "Which detail? (a) one (b) two")
	cli("q-write", str(n), "--note", "A trailing notice.")
	page.js(f"{VIEW}.refreshQuestion(true)")
	page.wait("new prompt displayed", f"{VIEW}.modal.question.open", True, 10)
	edited = "A draft for the prior question, revised"
	page.js(edit % json.dumps(edited))
	page.wait("typing preserves the new prompt warning", f"{VIEW}.modal.error", note, 10)
	page.js(f"({VIEW}.saveDialog(), {VIEW}.closeModal())")
	page.wait("dialog closed before restore", f"!{VIEW}.modal.kind", True, 10)
	page.js(f"{VIEW}.restoreDialog()")
	draft = f"[{VIEW}.modal.error, {VIEW}.modal.answer, {VIEW}.modal.question?.messages.filter(m => m.text === {json.dumps(edited)}).length]"
	page.wait("restored draft still needs review", draft, [note, edited, 0], 10)
	page.js(f"""(() => {{ const m = {VIEW}.modal, scroll = Element.prototype.scrollIntoView;
		m.from = m.question.messages.length - 1;
		m.showEarlier = false;
		Element.prototype.scrollIntoView = function (...args) {{
			if (this.matches('#dlg [role=log] .question-message')) window.reviewedQuestion = this.textContent;
			return scroll.apply(this, args);
		}};
		window.restoreQuestionScroll = () => Element.prototype.scrollIntoView = scroll;
	}})()""")
	page.js(f"{VIEW}.sendQuestion()")
	page.wait("first send reviews the new prompt", draft, [note, edited, 0], 10)
	page.wait("the folded ask is shown instead of the trailing notice",
	          f"Boolean({VIEW}.modal.showEarlier && window.reviewedQuestion?.includes('Which detail?'))", True, 10)
	page.js("window.restoreQuestionScroll()")
	page.js(f"{VIEW}.sendQuestion()")
	page.wait("second send saves without editing", draft, ["", "", 1], 20)
	cli("q-reply", str(n), "That answers the follow-up.")
	_close(page)
	refresh()
	page.wait("replied", row(n), [GREEN[:2]])
	page.js(f"{VIEW}.openQuestion({n}).then(() => true)")
	page.wait("close offered", BUTTONS, ["Close question", "Split", "Send"])
	_close(page)
	replied = int(cli("q-add", "Walk replied question", "--title", "Walk replied", "--project", "home").split("Q")[1].split()[0].rstrip(":,."))
	_open(page, replied)
	_send(page, "yes")
	page.wait("free text saved", f"!{VIEW}.modal.kind", True)
	cli("q-write", str(replied), "Done.")
	refresh()
	page.wait("replied without a handling record", row(replied), [GREEN[:2]])
	_open(page, replied)
	page.wait("answered in the dialog", STATE, ["Answered", False, False])
	_close(page)
	cli("q-done", str(replied), "finished")	# replied, the answer not handled: closed, not waiting
	refresh()
	page.wait("closed after a reply leaves the list", row(replied), [])
	page.js(f"{VIEW}.showClosed = true")
	page.wait("closed after a reply reads Closed", f"{ROWS}.filter(r => r[0] === {replied}).map(r => r[1])", ["Closed"])
	page.js(f"{VIEW}.showClosed = false")
	_open(page, replied)
	page.wait("closed after a reply, in the dialog", STATE, ["Closed", False, False])
	_close(page)
	unreplied = int(cli("q-add", "Walk unreplied question", "--title", "Walk unreplied", "--project", "home").split("Q")[1].split()[0].rstrip(":,."))
	_open(page, unreplied)
	_send(page, "yes")
	page.wait("free text saved", f"!{VIEW}.modal.kind", True)
	page.js(f"api('POST', '/questions/{unreplied}/close', {{}}).then(() => true)")
	refresh()
	page.wait("closed by the user without a reply: still waiting", row(unreplied), [WAITING[:2]])
	cli("q-handled", str(replied))
	cli("q-read", str(replied))
	assert "archived 0 closed" not in cli("archive-state", "--older-than", "0")
	refresh()
	_open(page, replied)
	page.wait("an archived question has no write box", "!!document.querySelector('#dlg.show textarea[aria-label=Message]')?.offsetParent", False)
	page.wait("and no Send", BUTTONS, [])
	_close(page)

	# Answer a merged prompt without answering the question that contains it.
	info = int(cli("q-add", "--title", "Update", "--project", "home", "--no-answer-needed", "Ready.").split("added Q")[1].split(":")[0])
	member = int(cli("q-add", "--title", "Member", "--project", "home", "Which? (a) one (b) two").split("added Q")[1].split(":")[0])
	cli("q-merge", info, member)
	refresh()
	_open(page, info)
	tab = f"document.querySelector('#merged-tab-{member}')"
	page.js(f"{tab}.click()")
	page.wait("merged choices", "!!document.querySelector('#merged-panel .btn-list button:not(:disabled)')", True)
	page.js("document.querySelector('#merged-panel .btn-list button').click()")
	page.wait("merged send", "!!document.querySelector('#merged-panel .btn-primary:not(:disabled)')", True)
	page.js("document.querySelector('#merged-panel .btn-primary').click()")
	page.wait("merged answer saved", f"{VIEW}.questionRow({member})?.answer_handled", False)
	page.wait("merged row and tab", f"[{row(member)}, {tab}.innerText.includes('Waiting for master'), {STATE}[0]]", [[WAITING[:2]], True, "For information"])
	cli("q-handled", member)
	refresh()
	page.wait("handled tab", f"[{row(member)}, {tab}.innerText.includes('Waiting for master')]", [[], False])
	_send(page, "More information?")
	page.wait("information follow-up", f"!{VIEW}.busy && !{VIEW}.modal.answer && [{row(info)}, {STATE}[0]]", [[WAITING[:2]], WAITING[0]])
	_close(page)


def _long_question(page, f):
	"""Seven exchanges: the last five show, the dialog opens at its end, keeps the place on a refresh and on unfolding."""
	def cli(*args):
		code, out = f.cli(*args)
		assert code == 0, out

	def text(word):
		return word + " says\n\n" + "\n\n".join("line %d of the message" % i for i in range(6)) + "\n\n| a | b |\n|---|---|\n| 1 | 2 |"

	n = int(f.ask(text("q0"), "home")[1].splitlines()[-1].split()[0].lstrip("Q"))
	def script_line(number, word):
		code = "import sys; sys.path.insert(0, %r); import master; master._submod('ledger').ledger_append([%r])" % (
			f.KIT, {"kind": "q", "id": number, "event": "script_result", "script_run": f"{number:024x}", "text": word,
			        "action": "abcd1234abcd", "started": "2026-01-01T00:00:00Z", "status": "done", "exit": 0, "note": ""})
		subprocess.run([sys.executable, "-I", "-c", code], env=f.ENV, cwd=f.PROJ, check=True)

	def follow(word):
		page.js(f"api('POST', '/questions/{n}/followup', {{text: {json.dumps(text(word))}}}).then(() => true)")

	for i in range(7):
		if i:
			follow("q%d" % i)
		if i == 4:	# a script ends between two messages of the user: both stay one exchange
			time.sleep(1.1)
			script_line(n, "s4 says")
			time.sleep(1.1)
			follow("q4b")
		cli("q-reply", str(n), text("r%d" % i))
	page.js(f"{VIEW}.refresh()")
	_open(page, n)
	five = ["%s%d" % (side, i) for i in range(2, 7) for side in "qr"]
	five[five.index("r4"):five.index("r4")] = ["s4", "q4b"]
	page.wait("current exchange and four before it", SHOWN, five)
	page.wait("earlier messages counted", EARLIER, ["Show earlier messages (4)"])
	page.wait("opens at the end", AT_END, True)
	grow = f"({BODY}.querySelector('[role=log]').insertAdjacentHTML('beforeend', '<div style=\"height:300px\"></div>'), true)"
	page.js(grow)	# what a late picture or text does
	page.wait("still at the end after late drawing", AT_END, True)
	_close(page)
	_open(page, n)
	page.wait("opens at the end once more", AT_END, True)
	page.js(f"(b => {{ b.dispatchEvent(new WheelEvent('wheel')); b.scrollTop = 120; return true; }})({BODY})")
	page.js(grow)
	time.sleep(0.5)
	assert page.js(BODY + ".scrollTop") == 120, "after the user scrolled, drawing moves nothing"
	_close(page)
	_open(page, n)
	page.wait("untouched dialog at its end", AT_END, True)
	top = page.js(BODY + ".scrollTop")
	cli("q-reopen", str(n), text("again"))
	page.js(f"{VIEW}.refresh()")
	page.wait("refresh shows the new message", SHOWN, five + ["again"])
	time.sleep(0.5)
	assert page.js(BODY + ".scrollTop") == top, "a refresh keeps the place, also before the user did anything"
	_send(page, "more from me")
	page.wait("a new exchange under an open dialog folds nothing away", SHOWN, five + ["again", "more"])
	page.wait("same earlier messages", EARLIER, ["Show earlier messages (4)"])
	first = f"Math.round([...document.querySelectorAll('#dlg.show .question-message')].find(e => e.textContent.includes('q2 says')).getBoundingClientRect().top)"
	page.js(f"({BODY}.scrollTop = 40, true)")
	before = page.js(first)
	page.js(f"({BODY}.querySelector('[role=log] > button').click(), true)")
	page.wait("all messages", SHOWN, ["q0", "r0", "q1", "r1"] + five + ["again", "more"])
	page.wait("unfolding keeps the reader at the same message, also when its button is gone", f"[{EARLIER}.length, Math.abs({first} - {before}) <= 2]", [0, True])
	page.js(f"({BODY}.scrollTop = 0, true)")
	_send(page, "sent with everything unfolded")
	last = f"""((b, m) => m.textContent.includes('everything unfolded') && m.getBoundingClientRect().top < b.bottom - 10 && m.getBoundingClientRect().bottom > b.top + 10)(
		{BODY}.getBoundingClientRect(), [...document.querySelectorAll('#dlg.show .question-message')].pop())"""
	page.wait("the sent message is in view", last, True)
	typed = "(t => { t.value = %s; t.dispatchEvent(new Event('input', {bubbles: true})); return true; })(document.querySelector('#dlg.show textarea[aria-label=Message]'))"
	room = f"""(() => {{ const t = document.querySelector('#dlg.show textarea[aria-label=Message]').getBoundingClientRect();
		const send = [...document.querySelectorAll('#dlg.show .btn-primary')].find(b => b.innerText.trim() === 'Send').getBoundingClientRect();
		return [t.height <= innerHeight * 0.3 + 2, send.height > 0 && send.bottom <= innerHeight, {BODY}.getBoundingClientRect().height > 80]; }})()"""
	for size in ((1280, 900),):
		page.resize(*size)
		page.js(typed % json.dumps("a long answer line\n" * 210))
		page.wait("room beside a long answer at %d px" % size[0], room, [True, True, True])
	page.js(typed % json.dumps(""))
	_close(page)
	_open(page, n)	# a second opening starts folded and at the end again
	page.wait("folded again", EARLIER, ["Show earlier messages (6)"])
	page.wait("at the end again", AT_END, True)
	_close(page)


def _buttons_question(page, f):
	"""A question with a script button: usable while open; inactive with `Open again` once closed, usable after that click."""
	folder = os.path.join(f.PROJ, "walk")
	os.makedirs(folder, exist_ok=True)
	with open(os.path.join(folder, "run.sh"), "w", encoding="utf-8", newline="\n") as stream:
		stream.write("#!/bin/sh\necho hello\n")
	os.chmod(os.path.join(folder, "run.sh"), 0o755)
	code, out = f.cli("q-add", "--title", "Walk buttons", "--action", "Demo", "walk/run.sh", "--", "Press it?")
	assert code == 0, out
	n = int(out.split("added Q")[1].split(":")[0])
	state = """(() => { const shown = e => !!e && e.offsetParent !== null; const run = document.querySelector('.modal.show .question-script');
	  const again = document.querySelector('.modal.show [data-test="open-again"]'); return [shown(run), run ? run.disabled : null, shown(again)]; })()"""
	page.js(f"{VIEW}.openQuestion({n})")
	page.wait("open question: button usable, no Open again", state, [True, False, False])
	code, out = f.cli("q-done", str(n))
	assert code == 0, out
	page.js(f"{VIEW}.refreshQuestion(true)")
	page.wait("closed question: inactive with Open again", state, [True, True, True])
	page.js("document.querySelector('.modal.show [data-test=\\'open-again\\']').click()")
	page.wait("opened again: button usable", state, [True, False, False])
	for command in (("q-action", str(n), "--clear"), ("q-reply", str(n), "Done."), ("q-action", str(n), "--action", "Demo", "walk/run.sh")):
		code, out = f.cli(*command)
		assert code == 0, out
	page.js(f"{VIEW}.refreshQuestion(true)")
	page.wait("answered question: inactive with Open again", state, [True, True, True])
	page.js("document.querySelector('.modal.show [data-test=\\'open-again\\']').click()")
	page.wait("answered question opened again: button usable", state, [True, False, False])
	_close(page)


def check_question_flow():
	"""Button and place of one question after each change, search order, last search order, bookmarks only."""
	node = shutil.which("node")
	if not node:
		return "SKIP", "node not installed"
	import itlib
	f = D.fixture()
	D.stop_server()
	path = os.path.join(itlib.TMP, "question_flow_browser.mjs")
	with open(path, "w", encoding="utf-8") as stream:
		stream.write(DRIVER)
	process = timer = profile = None
	try:
		process = itlib.spawn([node, path, D.server() + "/"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
		timer = threading.Timer(1200, itlib.kill, (process,))
		timer.start()
		page = Page(process)
		line = page.read("starting Chromium").decode("utf-8", "replace").split()
		if line[:1] == ["NOCHROME"]:
			return "SKIP", "Chrome not installed"
		pid, profile = int(line[1]), line[2]
		loaded = "new Promise(r => { const end = Date.now() + 20000; const look = () => window.Alpine ? r(true) : Date.now() > end ? r(false) : setTimeout(look, 200); look(); })"
		time.sleep(1)
		if not page.js(loaded):
			return "SKIP", "CDN libraries not loaded"
		_walk(page, f)
		page.js(f"""(() => {{ for (const t of ['Bookmarks only', 'Last search']) {{ const box = [...{PANEL}.querySelectorAll('label')].find(e => e.innerText.trim() === t)?.querySelector('input'); if (box?.checked) box.click(); }} return true; }})()""")
		_master_question(page, f)
		_long_question(page, f)
		_buttons_question(page, f)
		process.stdin.close()
		try:
			process.wait(30)
		except subprocess.TimeoutExpired as ex:
			raise AssertionError("browser driver did not exit after the test") from ex
		return "PASS", "every step, search order, last search order, bookmarks only, a followed-up master question, a long conversation, script buttons closed and opened again"
	except (AssertionError, ValueError) as ex:
		return "FAIL", str(ex)[:600]
	finally:
		if timer:
			timer.cancel()
		if process and process.poll() is None:
			itlib.kill(process)
			if profile:
				D.tkit.signal_fixture(pid, 9, profile, group=True)
				shutil.rmtree(profile, ignore_errors=True)
		D.stop_server()


check_question_flow.time_limit = 1500

CHECKS = [("dashboard_browser_question_flow", check_question_flow)]
