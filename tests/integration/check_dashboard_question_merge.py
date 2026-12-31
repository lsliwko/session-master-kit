"""Merge and split in the question dialog of a real page: similar questions, "Merge with..." by keyboard, the read-only tabs of
merged questions, the "Closed (merged)" view and Split; at 1280 px, light and dark.

Headless Chrome is driven as in check_dashboard_question_flow. Skips without Node, Chrome or the CDN libraries of the page.
SMK_PICTURES=DIR keeps a picture of each state there."""
import base64
import json
import os
import shutil
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dash_lib as D  # noqa: E402
import check_dashboard_question_flow as flow  # noqa: E402

DIALOG = "document.querySelector('#dlg.show')"
KEYS = {"Enter": 13, "Escape": 27, "ArrowRight": 39, "Tab": 9}
# The driver of the question flow, which also hands back the answer of a browser method (the picture of the page).
DRIVER = flow.DRIVER.replace("await send(asked.method, asked.params); console.log(JSON.stringify({ value: null }));",
                             "const r = await send(asked.method, asked.params); console.log(JSON.stringify({ value: r.result?.data ?? null }));")


def _key(page, key):
	base = {"key": key, "code": key, "windowsVirtualKeyCode": KEYS[key]}
	page.js({"method": "Input.dispatchKeyEvent", "params": dict(base, type="keyDown", **({"text": "\r"} if key == "Enter" else {}))})
	page.js({"method": "Input.dispatchKeyEvent", "params": dict(base, type="keyUp")})


def _visible(selector):
	return f"[...document.querySelectorAll('#dlg.show {selector}')].filter(e => e.offsetParent !== null).length"


def _type(page, selector, text):
	page.js(f"(t => {{ t.focus(); t.value = {json.dumps(text)}; t.dispatchEvent(new Event('input', {{bubbles: true}})); return true; }})({DIALOG}.querySelector('{selector}'))")


def _focused(page, what, expression):
	page.wait("focus on " + what, f"(e => !!e && document.activeElement === e)({expression})", True)


def _fits(page, where):
	page.wait("no sideways scrolling " + where, f"(b => b.scrollWidth <= b.clientWidth + 1)({DIALOG}.querySelector('.question-body'))", True)


def _picture(page, name):
	folder = os.environ.get("SMK_PICTURES")
	if not folder:
		return
	time.sleep(0.4)	# the dialog fades in
	data = page.js({"method": "Page.captureScreenshot", "params": {"format": "jpeg", "quality": 80}})
	with open(os.path.join(folder, name + ".jpg"), "wb") as out:
		out.write(base64.b64decode(data))


def _walk(page, f, width, height, theme):
	tag = "%d-%s" % (width, theme)
	page.resize(width, height)
	page.js(f"(document.documentElement.dataset.bsTheme = '{theme}', true)")
	word = "Harbour%d%s" % (width, theme)	# words of its own: the lists of other runs stay out

	def add(title, text, *more):
		code, out = f.cli("q-add", "--title", title, *more, text)
		assert code == 0, out
		return int(out.split("added Q")[1].split(":")[0])
	a = add(f"{word} crane colour", f"Which colour for the {word} crane?")
	b = add(f"{word} crane paint", f"Should the {word} crane paint be blue?\n(a) Yes, blue\n(b) No, another colour which is described here in some more words", "--default", "a")
	code, out = f.cli("q-write", b, "--note", f"A plain line on the {word} crane paint")	# unread: news until it is merged
	assert code == 0, out
	code, out = f.cli("q-similar", a)	# makes the noted lists now; an open page's worker does it within seconds
	assert code == 0, out
	flow._open(page, a)	# waits out the fade-in: its end moves the focus
	page.wait("similar questions offered", _visible('select[aria-label="Similar questions"]'), 1)
	page.wait("the offered one", f"[...{DIALOG}.querySelectorAll('select[aria-label=\"Similar questions\"] option')].map(o => Number(o.value)).includes({b})", True)
	_fits(page, "with the merge tools")
	_picture(page, f"similar-{tag}")

	# the whole merge by keyboard
	page.js(f"({DIALOG}.querySelector('#merge-open').focus(), true)")
	_key(page, "Enter")
	_focused(page, "the search field", "document.getElementById('merge-query')")
	_key(page, "Escape")
	page.wait("Escape closes the search only", f"[{_visible('[data-test=merge-panel]')}, !!{DIALOG}]", [0, True])
	_focused(page, "the merge button again", "document.getElementById('merge-open')")
	_key(page, "Enter")
	_focused(page, "the search field", "document.getElementById('merge-query')")
	_type(page, "#merge-query", word)
	_key(page, "Enter")
	page.wait("one question found", _visible('[data-test=merge-panel] .list-group-item'), 1, 150)
	page.js(f"({DIALOG}.querySelector('[data-test=merge-panel] .list-group-item').focus(), true)")
	_key(page, "Enter")
	_focused(page, "the confirmation", "document.getElementById('merge-confirm')")
	page.wait("its last messages", f"{DIALOG}.querySelector('[data-test=merge-panel]').innerText.includes('paint be blue')", True)
	_fits(page, "with the confirmation")
	_picture(page, f"confirm-{tag}")
	_key(page, "Enter")
	page.wait("merged, the open question stays", f"[{flow.VIEW}.modal.question.id, {_visible('[role=tab]')}]", [a, 1], 150)

	# the tab: whole and read only
	page.js(f"({DIALOG}.querySelector('#merged-tab-{b}').focus(), true)")
	_key(page, "Enter")
	page.wait("the merged conversation", f"!!{DIALOG}.querySelector('#merged-panel')?.innerText.includes('paint be blue')", True)
	page.wait("its choices to answer with", _visible('#merged-panel .btn-list button:not([disabled])'), 2)
	page.js(f"({DIALOG}.querySelector('#merged-panel').scrollIntoView(), true)")
	_fits(page, "with the tab")
	_picture(page, f"tab-{tag}")

	# a merge by somebody else while the dialog is open: only the links of the question change
	c = add(f"{word} crane rope", "Which rope?")
	code, out = f.cli("q-merge", a, c)
	assert code == 0, out
	page.wait("the tab of the other writer's merge", _visible(f"#merged-tab-{c}"), 1, 150)

	# split
	page.wait("Split needs text", f"{DIALOG}.querySelector('[data-test=split]').disabled", True)
	_type(page, "textarea[aria-label=Message]", f"{word} second matter\nwith more detail")
	page.wait("Split is on", f"{DIALOG}.querySelector('[data-test=split]').disabled", False)
	page.js(f"({DIALOG}.querySelector('[data-test=split]').focus(), true)")
	_key(page, "Enter")
	_focused(page, "the title", "document.getElementById('split-title')")
	page.wait("first line as the title", "document.getElementById('split-title').value", f"{word} second matter")
	_fits(page, "with the split form")
	_picture(page, f"split-{tag}")
	_key(page, "Enter")
	page.wait("the new question", f"{flow.VIEW}.modal.question?.split_from ?? null", a, 150)
	page.wait("copied messages name their origin", f"{_visible('[data-test=origin]')} > 0", True)
	_fits(page, "of the new question")
	_picture(page, f"new-{tag}")

	# the merged question itself
	flow._close(page)
	page.js(f"{flow.VIEW}.openQuestion({b}).then(() => true)")
	page.wait("closed as merged", f"{DIALOG}?.querySelector('.question-header')?.innerText.includes('Closed (merged)') ?? false", True)
	page.wait("no write box, no send, no split", f"[...document.querySelectorAll('#dlg.show textarea, #dlg.show .modal-footer button, #dlg.show #merge-open')].filter(e => e.offsetParent !== null).map(e => e.outerHTML.slice(0, 120)).join()", "")
	page.wait("its choices to read there", f"[{_visible('[data-test=merged-choices] button[disabled]')}, {_visible('[data-test=merged-choices] button')}]", [2, 2])
	page.wait("nothing to edit there", f"[{_visible('button[aria-label=\"Edit title\"]')}, {DIALOG}.querySelector('#conversation-project').disabled, {DIALOG}.querySelector('#conversation-topic').readOnly]", [0, True, True])
	_fits(page, "of the merged question")
	_picture(page, f"merged-{tag}")
	page.js(f"({DIALOG}.querySelector('[data-test=merged-into]').focus(), true)")
	_key(page, "Enter")
	page.wait("the link leads to the open one", f"{flow.VIEW}.modal.question?.id ?? null", a)
	flow._close(page)
	page.wait("the merged one is not in the open list, its unread line or not", f"{flow.VIEW}.questionsShown().some(q => q.id === {b})", False)
	page.wait("it is closed as merged, with no news and no button for a bookmark", f"(q => [{flow.VIEW}.questionState(q), {flow.VIEW}.questionAction(q), {flow.VIEW}.questionHasReply(q), q.can_bookmark])({flow.VIEW}.questionRow({b}))", ["Closed (merged)", "Closed (merged)", False, False])


def check_question_merge():
	"""Merge and split in the dialog at both widths and in both themes."""
	node = shutil.which("node")
	if not node:
		return "SKIP", "node not installed"
	import itlib
	f = D.fixture()
	D.stop_server()
	path = os.path.join(itlib.TMP, "question_merge_browser.mjs")
	with open(path, "w", encoding="utf-8") as stream:
		stream.write(DRIVER)
	process = timer = profile = None
	try:
		process = itlib.spawn([node, path, D.server() + "/"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
		timer = threading.Timer(280, itlib.kill, (process,))
		timer.start()
		line = process.stdout.readline().decode("utf-8", "replace").split()
		if line[:1] == ["NOCHROME"]:
			return "SKIP", "Chrome not installed"
		pid, profile = int(line[1]), line[2]
		page = flow.Page(process)
		time.sleep(1)
		if not page.js("new Promise(r => { const end = Date.now() + 20000; const look = () => window.Alpine ? r(true) : Date.now() > end ? r(false) : setTimeout(look, 200); look(); })"):
			return "SKIP", "CDN libraries not loaded"
		page.wait("page ready", f"!!{flow.VIEW}.panels && !!{flow.PANEL}", True, 150)
		for theme in ("light", "dark"):
			_walk(page, f, 1280, 900, theme)
		process.stdin.close()
		process.wait(75)
		return "PASS", "merge and split by keyboard, tab, merged view, not listed as open; 1280 px, light and dark"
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


check_question_merge.time_limit = 1600

CHECKS = [("dashboard_browser_question_merge", check_question_merge)]
