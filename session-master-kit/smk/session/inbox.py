"""The master inbox: posts, cursor, acknowledge and collapse."""
import os
import re
import sys

from smk.base.errors import KitError
from smk.base import timefmt
from smk.session import home
from smk.session import locking
from smk.session import master_lock
from smk.session import processes
from smk.session import running
from smk.base import signals
from smk.session.home import P
from smk.base import platform_compat as PC
open = PC.text_open  # text files are UTF-8 on every OS


_INBOX_WARNED = set()
ANSWER_REMINDER_REPEAT_SECONDS = 6 * 60 * 60


def read_inbox():
	"""Posts (one JSON object per line) + the ack cursor. 10.8.1: a corrupt line (interrupted post) becomes a placeholder post with a
	one-time warning, so post numbers and the cursor stay aligned and inbox/claim/archive-state keep working."""
	posts = []
	sf = PC.state_files()
	for i, p, raw in sf.read_jsonl(master_lock.INBOX, sf.is_object, errors="replace"):
		if p is None:
			l = raw.decode("utf-8", "replace")
			if i not in _INBOX_WARNED:
				_INBOX_WARNED.add(i)
				print("WARNING: inbox line %d is not a valid post (kept as a placeholder): %s" % (i, l[:60]), file=sys.stderr)
			p = {"ts": "", "from": "?", "pid": None, "text": "(unreadable post, inbox line %d)" % i, "corrupt": True, "raw": l[:2000]}
		if home.PROJECTS:
			p.setdefault("project_id", "home")
		posts.append(p)
	try:
		with locking._open_retry(master_lock.CURSOR) as f:
			cur = int(f.read().strip() or 0)
	except Exception:
		cur = 0
	return posts, cur


def post(sender, text, to=None, quiet=False, project_id=None, answer_id=None):
	"""Append a post from SENDER (optionally addressed TO a session) to the inbox and print the follow-up hint; return its number.

	The hint names the master to message, or says the poster is the master (nothing to forward). QUIET suppresses the hint."""
	os.makedirs(os.path.dirname(master_lock.INBOX), exist_ok=True)
	entry = {"ts": timefmt.format_local(), "from": sender, "pid": processes.session_pid(), "text": text}
	entry["project_id"] = project_id or ((home.PROJECTS.selected or running.agent_project(sender) or home.PROJECTS.current()) if home.PROJECTS else "home")
	ft = master_lock.current_fence_token()
	if ft > 0:
		entry["fence"] = ft
	if to:
		entry["to"] = to
	if answer_id:
		entry["answer_id"] = answer_id
	with open(master_lock.GUARD, "a+") as g:
		locking.lock_ex(g)
		PC.state_files().append_jsonl(master_lock.INBOX, [entry], ensure_ascii=False)	# a cut last line (writer killed mid-append) does not swallow this post
		with open(master_lock.INBOX, "rb") as cf:	# bytes: one invalid UTF-8 byte must not fail the post after it is stored
			n = cf.read().count(b"\n")
	try:
		lock = master_lock.live_lock()
	except OSError:	# the post is stored: a busy lock must not make the caller post it again
		lock = master_lock.read_lock()
	if not quiet:
		target = to or (master_lock.lock_label(lock) if lock else "NONE")
		if not to and lock and lock.get("pid") and lock.get("pid") == entry["pid"]:	# the poster IS the master: nobody to forward to
			print(f"posted #{n}; you are the master: the post waits in the inbox for older or other sessions (`master.py inbox`)")
		else:
			print(f"posted #{n}" + (f" (to {to})" if to else "") + f"; now message the same text to: {target}")
	signals.emit("inbox_post", n=n, sender=sender, text=text, master=(lock or {}).get("name"), inbox_path=master_lock.INBOX)	# 10.1.0
	return n


def _inbox_own(e, lock, me=-1):
	"""T80: a post written by the current master itself (its own name, from the master's own process) is never 'unread' for it.
	Other senders (dashboard, task-loop, agents) stay visible even when they share the session pid. ME = session_pid() when the caller has it already (-1 = look it up)."""
	if not lock or not lock.get("name") or e.get("from") != lock["name"] or e.get("pid") != lock.get("pid"):
		return False
	return lock.get("pid") == (processes.session_pid() if me == -1 else me) and processes.owner_state(lock) == "alive"	# process lookups last


def inbox_collapse(unread, full=False, lock=None):
	"""T80: (own posts skipped, display lines). Repetitive posts (same text apart from task numbers, from the same sender) fold into one line."""
	me = -1 if full or not unread else processes.session_pid()	# one process lookup for all posts
	own = [] if full else [i for i, e in unread if _inbox_own(e, lock, me)]
	rest = [(i, e) for i, e in unread if i not in own]
	groups = {}
	for i, e in rest:
		key = (e.get("from"), e.get("to"), re.sub(r"\bT\d+\b", "Tn", e.get("text", "")), e.get("project_id", "home"))
		groups.setdefault(key, []).append((i, e))
	lines, done = [], set()
	for i, e in rest:
		key = (e.get("from"), e.get("to"), re.sub(r"\bT\d+\b", "Tn", e.get("text", "")), e.get("project_id", "home"))
		g = groups[key]
		tag = "[" + key[3] + "] " if home.PROJECTS else ""
		if full or len(g) < 3:
			to_tag = f" [to {e['to']}]" if e.get("to") else ""
			lines.append(f"{tag}#{i} {e['ts']} {e['from']}{to_tag}: {e['text']}")
		elif key not in done:
			done.add(key)
			ids = ",".join(re.findall(r"\bT\d+\b", " ".join(x["text"] for _, x in g))[:12])
			lines.append(f"{tag}#{g[0][0]}-#{g[-1][0]} {g[-1][1]['ts']} {e['from']}: \"{key[2][:80]}\" x{len(g)}" + (f" ({ids}{',...' if len(g) > 12 else ''})" if ids else ""))
	return len(own), lines


def inbox(recipient=None, full=False):
	"""Print the unread inbox posts (optionally only those for RECIPIENT; FULL shows whole texts)."""
	posts, cur = read_inbox()
	unread = list(enumerate(posts[cur:], cur + 1))
	if recipient:
		unread = [(i, e) for i, e in unread if e.get("to") == recipient]
	own, lines = inbox_collapse(unread, full, master_lock.read_lock())
	if not lines:
		print(f"inbox empty ({len(posts)} handled)" + (f" for {recipient}" if recipient else "") + (f"; {own} own post(s) skipped" if own else ""))
		return
	for l in lines:
		print(l)
	if own:
		print(f"({own} own post(s) skipped; inbox --full shows all)")
	print(home.msg("inbox_act", n=len(posts)))


def ack(n):
	"""Advance the inbox read cursor to post number `n` (never backwards, never past the last post); master only."""
	os.makedirs(os.path.dirname(master_lock.GUARD), exist_ok=True)
	me = processes.session_pid()
	with open(master_lock.GUARD, "a+") as g:
		locking.lock_ex(g)
		owner = master_lock.master_blocks(me, locked=True)
		if owner:
			raise KitError(f"BLOCKED (master lock): inbox ack is master-only. Master is {owner}.")
		posts, cur = read_inbox()
		n = max(cur, min(n, len(posts)))
		P.write_atomic(master_lock.CURSOR, str(n))	# 10.8.1: fsync + replace_retry
	print(f"handled up to #{n}; unread {len(posts) - n}")
