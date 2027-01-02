"""The master inbox: posts, cursor, acknowledge and collapse."""
import base64
import glob
import hashlib
import json
import os
import re
import sys

from smk.ledger import access
from smk.base.errors import KitError
from smk.base.flat import submod
from smk.base import timefmt
from smk.session import batching
from smk.session import home
from smk.session import locking
from smk.session import master_lock
from smk.session import moot
from smk.session import processes
from smk.session import running
from smk.base import signals
from smk.session.home import P
from smk.base import platform_compat as PC
open = PC.text_open  # text files are UTF-8 on every OS


_INBOX_WARNED = set()
ANSWER_REMINDER_REPEAT_SECONDS = 6 * 60 * 60


def _offset():
	"""Number of archived posts, added to the physical cursor when reporting its position."""
	try:
		with locking._open_retry(master_lock.INBOX + ".offset") as f:
			value = int(f.read())
	except FileNotFoundError:
		return 0
	except ValueError:
		raise KitError("Invalid inbox archive offset.") from None
	if value < 0:
		raise KitError("Invalid inbox archive offset.")
	return value


def _cursor():
	"""Return the number of acknowledged rows in the live file."""
	try:
		with locking._open_retry(master_lock.CURSOR) as f:
			return int(f.read().strip() or 0)
	except (FileNotFoundError, ValueError):
		return 0


def _append_at(path, start, data):
	"""Complete an archive append at its recorded byte offset, including a partially written last row."""
	with open(path, "a+b") as f:
		if f.seek(0, 2) < start:
			raise KitError("Inbox archive is shorter than its recorded position.")
		if start:
			f.seek(start - 1)
			if f.read(1) != b"\n":
				data = b"\n" + data
		f.seek(start)
		tail = f.read(len(data) + 1)
		if not data.startswith(tail):
			raise KitError("Inbox archive changed during recovery.")
		if len(tail) < len(data):
			f.write(data[len(tail):])
		f.flush()
		os.fsync(f.fileno())


def _finish_archive(plan):
	"""Replay a durable archive plan under GUARD. Renaming the staged file consumes the commit marker.

	The cursor changes only after staging. With the new cursor, a missing stage proves replacement
	even if later arrivals have recreated the original inbox byte for byte.
	"""
	path = master_lock.INBOX
	stage = path + ".staged"
	cur = _cursor()
	if cur not in (plan["old_cursor"], plan["new_cursor"]):
		raise KitError("Inbox cursor changed during archive recovery.")
	kept = base64.b64decode(plan["kept"], validate=True)
	with locking._open_retry(path, "rb") as f:
		live = f.read()
	if cur == plan["old_cursor"] or os.path.exists(stage):
		size = plan["size"]
		if hashlib.sha256(live[:size]).hexdigest() != plan["sha256"]:
			raise KitError("Inbox changed during archive recovery.")
		folder = os.path.join(os.path.dirname(path), "archive")
		os.makedirs(folder, exist_ok=True)
		for name, start, rows in plan["appends"]:
			if not re.fullmatch(r"(?:damaged-inbox-lines|master-inbox-\d{4}-\d{2})\.jsonl", name):
				raise KitError("Invalid inbox archive destination.")
			_append_at(os.path.join(folder, name), start, base64.b64decode(rows, validate=True))
		# A writer may have completed a cut line before appending its first new post.
		tail = live[size:]
		if live[size - 1:size] != b"\n" and tail.startswith(b"\n"):
			tail = tail[1:]
		P.write_atomic(stage, kept + tail)
		P.write_atomic(master_lock.CURSOR, str(plan["new_cursor"]))
		P.replace_retry(stage, path)
	elif not live.startswith(kept):
		raise KitError("Compacted inbox changed during archive recovery.")
	P.write_atomic(path + ".offset", str(plan["offset"]))
	P.unlink_retry(path + ".pending")


def recover_archive(locked=False, dry_run=False):
	"""Finish an interrupted archive before using the inbox. A dry run leaves all files untouched."""
	pending = master_lock.INBOX + ".pending"
	if not locked:
		if os.path.exists(pending):
			with open(master_lock.GUARD, "a+") as g:
				locking.lock_ex(g)
				recover_archive(locked=True, dry_run=dry_run)
		return
	status, plan, why = PC.state_files().load_json(pending, dict)
	if status == "missing":
		return
	if dry_run:
		raise KitError("Inbox archive recovery is pending. Run inbox before the dry run.")
	if status != "ok":
		raise KitError("Cannot read the inbox archive plan: " + why)
	try:
		_finish_archive(plan)
	except (KeyError, ValueError, TypeError) as ex:
		raise KitError("Invalid inbox archive plan.") from ex


def archive_posts(groups, kept, old_cursor, new_cursor):
	"""Record the exact monthly appends and compacted rows before changing any inbox data under GUARD."""
	path = master_lock.INBOX
	with locking._open_retry(path, "rb") as f:
		raw = f.read()
	sf = PC.state_files()
	original = sf.parse_jsonl(raw, sf.is_object, name="master-inbox.jsonl")
	damaged = [line for _, p, line in original if p is None]
	folder = os.path.join(os.path.dirname(path), "archive")
	batches = [(os.path.join(folder, "master-inbox-%s.jsonl" % ym), groups[ym]) for ym in sorted(groups)]
	files = [dest for dest, _ in batches]
	if damaged:
		batches.insert(0, (os.path.join(folder, "damaged-inbox-lines.jsonl"), damaged))

	def encode(rows):
		"""Keep the exact bytes, including invalid UTF-8 in damaged rows."""
		data = b"".join((r if isinstance(r, bytes) else json.dumps(r, ensure_ascii=False).encode("utf-8")) + b"\n" for r in rows)
		return base64.b64encode(data).decode("ascii")

	appends = []
	for dest, rows in batches:
		try:
			start = os.path.getsize(dest)
		except FileNotFoundError:
			start = 0
		appends.append([os.path.basename(dest), start, encode(rows)])
	plan = {"old_cursor": old_cursor, "new_cursor": new_cursor, "offset": _offset() + len(original) - len(kept),	# every line that leaves the file, once
	        "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest(), "kept": encode(kept), "appends": appends}
	sf.write_json(path + ".pending", plan)
	_finish_archive(plan)
	return files


def read_inbox(locked=False, dry_run=False, *, wait=None):
	"""Read posts and their physical cursor together. Keep corrupt lines as numbered placeholders."""
	if not locked:
		if not os.path.exists(master_lock.INBOX) and not os.path.exists(master_lock.CURSOR):
			return [], 0
		with locking.master_guard(master_lock.GUARD, dry_run, wait):
			return read_inbox(locked=True, dry_run=dry_run)
	recover_archive(locked=True, dry_run=dry_run)
	sf = PC.state_files()
	rows = sf.preview_inbox(master_lock.INBOX, heal=not dry_run)
	offset = _offset()
	posts = []
	for i, p, raw in rows:
		if p is None:
			l = raw.decode("utf-8", "replace")
			if i not in _INBOX_WARNED:
				_INBOX_WARNED.add(i)
				print("WARNING: inbox line %d is not a valid post (kept as a placeholder): %s" % (i, PC.terminal_text(l[:60])), file=sys.stderr)
			p = {"ts": "", "from": "?", "pid": None, "text": "(unreadable post, inbox line %d)" % i, "corrupt": True, "raw": l[:2000]}
		if home.PROJECTS:
			p.setdefault("project_id", "home")
		p.setdefault("inbox_id", offset + len(posts) + 1)
		posts.append(p)
	cur = _cursor()
	if cur > len(posts):	# only a preview gets here: it repairs nothing
		print("INBOX ALARM: the read position is past the last row; all rows are shown as unread.", file=sys.stderr)
		cur, posts = 0, [{k: v for k, v in p.items() if k != "handled"} for p in posts]
	return posts, cur


def _holds(path, text):
	"""False when the file PATH does not hold TEXT, True also when it cannot be read."""
	try:
		with open(path, "rb") as f:
			return text.encode("ascii") in f.read()
	except FileNotFoundError:
		return False
	except OSError:
		return True


def _answer_post_id(answer_id):
	"""Find an existing answer post under GUARD, including acknowledged and archived posts."""
	plain = re.fullmatch("[0-9a-f]{32}", answer_id)	# such a one stands in the file as it is: a file without it needs no parsing
	sf = PC.state_files()
	if not plain or _holds(master_lock.INBOX, answer_id):
		for post in read_inbox(locked=True)[0]:
			if post.get("answer_id") == answer_id:
				return post["inbox_id"]
	folder = os.path.join(os.path.dirname(master_lock.INBOX), "archive")
	for path in glob.iglob(os.path.join(glob.escape(folder), "master-inbox-*.jsonl")):
		if plain and not _holds(path, answer_id):
			continue
		for _, post, _ in sf.preview_inbox(path, heal=False):
			if post and post.get("answer_id") == answer_id:
				return post["inbox_id"]
	return None


def post(sender, text, to=None, quiet=False, project_id=None, answer_id=None, owner=None, report=None):
	"""Append a post from SENDER (optionally addressed TO a session) to the inbox and print the follow-up hint; return its number.

	The hint names the master to message, or says the poster is the master (nothing to forward). QUIET suppresses the hint.
	ANSWER_ID makes answer delivery idempotent. Return None if REPORT lost its claim before delivery, or 0 when the post joins
	the one message of an author answer (smk.ledger.host.one_post)."""
	if to is None and owner is None and report is None:
		from smk.ledger import host as ledger_host
		if ledger_host.collect_post(sender, text, quiet, project_id, answer_id):
			return 0
	os.makedirs(os.path.dirname(master_lock.INBOX), exist_ok=True)
	entry = {"ts": timefmt.format_local(offset=True), "from": sender, "pid": processes.session_pid(), "text": text}
	entry["project_id"] = project_id or ((home.PROJECTS.selected or running.agent_project(sender) or home.PROJECTS.current()) if home.PROJECTS else "home")
	if os.environ.get("SMK_AGENT_JOB") == sender and os.environ.get("SMK_AGENT_RUN"):
		entry["run_id"] = os.environ["SMK_AGENT_RUN"]	# two runs of one job can start and post in the same second
	ft = master_lock.current_fence_token()
	if ft > 0:
		entry["fence"] = ft
	if to:
		entry["to"] = to
	if answer_id:
		entry["answer_id"] = answer_id
	with open(master_lock.GUARD, "a+") as g:
		locking.lock_ex(g)
		if report is not None:
			if not any(e.get("agent") == report["agent"] and e.get("run_id") == report["run_id"]
			           and e.get("reporting") == report["reporting"] for e in running.read_procs()):
				return None
			entry["run_id"] = report["run_id"]
		if owner is not None:
			entry["fence"] = master_lock.verify_owner_fence(owner)["fence_token"]
		recover_archive(locked=True)
		if answer_id:
			existing = _answer_post_id(answer_id)
			if existing is not None:
				return existing
		_offset()	# a damaged offset file refuses the post before it is stored
		n = PC.state_files().append_inbox(master_lock.INBOX, entry)
	try:
		lock = master_lock.read_lock() if owner is not None else master_lock.live_lock()
	except OSError:	# the post is stored: a busy lock must not make the caller post it again
		lock = master_lock.read_lock()
	if not quiet:
		target = to or (master_lock.lock_label(lock) if lock else "NONE")
		if not to and lock and lock.get("pid") and lock.get("pid") == entry["pid"]:	# the poster IS the master: nobody to forward to
			print(f"posted #{n}; you are the master: the post waits in the inbox for older or other sessions (`master.py inbox`)")
		else:
			print(PC.terminal_text(f"posted #{n}" + (f" (to {to})" if to else "") + f"; now message the same text to: {target}"))
	signals.emit("inbox_post", n=n, sender=sender, text=text, master=(lock or {}).get("name"), inbox_path=master_lock.INBOX)	# 10.1.0
	return n


def _inbox_own(e, lock, me=-1):
	"""T80: a post written by the current master itself (its own name, from the master's own process) is never 'unread' for it.
	Other senders (dashboard, task-loop, agents) stay visible even when they share the session pid. ME = session_pid() when the caller has it already (-1 = look it up)."""
	if not lock or not lock.get("name") or e.get("from") != lock["name"] or e.get("pid") != lock.get("pid"):
		return False
	return lock.get("pid") == (processes.session_pid() if me == -1 else me) and processes.owner_state(lock) == "alive"	# process lookups last


def _for_display(e):
	"""The post E with a text in every field that is shown or grouped by; a damaged post can hold anything there. The stored post stays."""
	fix = {} if isinstance(e.get("text"), str) else {"text": str(e.get("text", ""))}
	for field, missing in (("from", "?"), ("to", None), ("project_id", "home")):
		value = e.get(field)
		if not isinstance(value, str) and (field in e or field == "from"):
			fix[field] = str(value) if value else missing
	if not isinstance(e.get("ts", ""), str):
		fix["ts"] = str(e["ts"])
	return dict(e, **fix) if fix else e


def inbox_collapse(unread, full=False, lock=None, merge=None):
	"""T80: (own posts skipped, display lines). Repetitive posts (same text apart from task numbers, from the same sender) fold into one line."""
	me = -1 if full or not unread else processes.session_pid()	# one process lookup for all posts
	own = [] if full else [i for i, e in unread if _inbox_own(e, lock, me)]
	rest = [(i, _for_display(e)) for i, e in unread if i not in own]
	groups = {}
	for i, e in rest:
		if "ts" not in e:
			continue
		key = (e.get("from"), e.get("to"), re.sub(r"\bT\d+\b", "Tn", e.get("text", "")), e.get("project_id", "home"))
		groups.setdefault(key, []).append((i, e))
	merged = batching.merge_state_posts([(i, e) for i, e in rest if "ts" in e]) if (not full if merge is None else merge) else {}
	lines, done = [], set()
	for i, e in rest:
		if i in merged:
			if merged[i]:
				lines.append(merged[i])
			continue
		if "ts" not in e:
			lines.append(f"#{i} (inbox line without ts, skipped)")
			continue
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
	return len(own), [PC.terminal_text(line) for line in lines]


def _note_printed(lines):
	"""Tell the ledger which author messages LINES showed this session (smk.ledger.seen)."""
	try:
		access.current(submod).note_printed("\n".join(lines))
	except (OSError, KitError):
		pass


def inbox(recipient=None, full=False):
	"""Print the unread inbox posts (optionally only those for RECIPIENT; FULL shows whole texts)."""
	posts, cur = read_inbox()
	unread = [(p["inbox_id"], p) for p in posts[cur:] if not p.get("handled")]
	handled = len(posts) - len(unread)
	if recipient:
		unread = [(i, e) for i, e in unread if e.get("to") == recipient]
	own, lines = inbox_collapse(unread, full, master_lock.read_lock())
	if not lines:
		print(PC.terminal_text(f"inbox empty ({handled} handled)" + (f" for {recipient}" if recipient else "") + (f"; {own} own post(s) skipped" if own else "")))
		return
	for l in lines:
		print(l)
	_note_printed(lines)
	if own:
		print(f"({own} own post(s) skipped; inbox --full shows all)")
	if recipient:
		print("-> Review the unfiltered inbox (master.py inbox) before acknowledging posts.")
	else:
		print(home.msg("inbox_act", n=posts[-1]["inbox_id"]))


def drop(ids):
	"""Mark the posts IDS handled: they need nothing any more (smk.session.moot). Master only; never raises."""
	ids = set(ids)
	if not ids or not os.path.exists(master_lock.INBOX):
		return
	try:
		with open(master_lock.GUARD, "a+") as g:
			locking.lock_ex(g)
			if master_lock.master_blocks(processes.session_pid(), locked=True):
				return
			recover_archive(locked=True)
			sf = PC.state_files()
			sf.heal_inbox(master_lock.INBOX)
			rows = sf.read_jsonl(master_lock.INBOX, sf.is_object)
			offset, cur = _offset(), max(0, min(_cursor(), len(rows)))
			posts, updated = [p or {} for _, p, _ in rows], []
			for i, (_, p, raw) in enumerate(rows):
				if i >= cur and p and p.get("inbox_id", offset + i + 1) in ids:
					p["handled"] = True
					posts[i] = raw = p
				updated.append(raw)
			sf.rewrite_jsonl(master_lock.INBOX, updated, ensure_ascii=False)
			end = _advance_handled(posts, cur)
			if end != cur:
				P.write_atomic(master_lock.CURSOR, str(end))
	except (OSError, KitError) as ex:
		print(f"Inbox drop unavailable: {ex}", file=sys.stderr)


def deliver(pid, lock, unread, reported=()):
	"""Print UNREAD ((id, post) pairs) as one delivery to the session PID; moot task-loop posts are dropped instead. REPORTED:
	agent jobs whose end is reported with this delivery. -> True when something was printed."""
	facts = moot.Facts(reported)
	gone = [i for i, p in unread if moot.moot(p, facts)]
	if lock.get("pid") == pid:
		drop(gone)
	unread = [(i, p) for i, p in unread if i not in gone]
	if not unread:
		return False
	print(f"{len(unread)} unread post(s), session {pid} was idle:")
	printed = [line[:300] for line in inbox_collapse(unread, full=True, lock=lock, merge=True)[1]]
	for line in printed:
		print(line)
	sys.stdout.flush()	# recorded only once it is out
	_note_printed(printed)
	if lock.get("pid") == pid:
		batching.mark_delivered(lock.get("fence_token"), [i for i, _p in unread])
		batching.close_window(lock.get("fence_token"))
	return True


def waiting_posts(pid):
	"""The unread posts of the session PID that no listener has delivered, as (id, post) pairs."""
	posts, cur = read_inbox()
	lock = master_lock.read_lock() or {}
	done = batching.delivered(lock.get("fence_token"))[1]
	return lock, [(p["inbox_id"], p) for p in posts[cur:]
	              if not p.get("handled") and not _inbox_own(p, lock, pid) and str(p["inbox_id"]) not in done]


def wait_for_posts(pid, provider=None, hours=2.0, other_after=None, every=5.0, due=None, watch=None):
	"""inbox-wait: wait until unread posts are there while the session PID is idle (a busy session sees them through its hooks).
	Urgent posts (smk.session.batching) count at once, others OTHER_AFTER seconds (default: the wake window; off: 600) after the
	first unread post. A post already delivered and still unread comes again 600 s after this waiter saw it. All unread posts are
	printed together. A host without activity data counts as idle.
	WATCH (smk.agents.listening.Watch) gives what it holds along with the posts.
	Return 0 (posts printed), 3 (nothing within HOURS) or 4 (the session ended)."""
	import time
	end, seen = time.monotonic() + hours * 3600, {}
	delay = (batching.window() or 600.0) if other_after is None else other_after
	again = 600.0 if other_after is None else other_after
	first = batching.delivered((master_lock.read_lock() or {}).get("fence_token"))[0]
	aged = batching.window() > 0	# the window off: counted from first sight only
	try:
		expired, ends = False, None
		from smk.base import suspension
		while not expired:
			if suspension.active():
				return 4
			expired = time.monotonic() >= end	# one last look: the limit may end inside a window
			if not processes.alive(pid) and PC.pid_alive(pid) is False:	# an unreadable process table is no proof
				print(f"session {pid} ended")
				return 4
			batching.beat(pid, every)
			started = due() if due else []
			if started:
				print("started: batch %s (master.py batch)" % ", ".join(map(str, started)))
				if (master_lock.read_lock() or {}).get("pid") == pid:
					batching.count("inbox-wait")
				return 0
			if P.session_activity(pid, provider) != "busy":
				posts, cur = read_inbox()
				lock, now = master_lock.read_lock() or {}, time.monotonic()
				unread = [(p["inbox_id"], p) for p in posts[cur:] if not p.get("handled") and not _inbox_own(p, lock, pid)]
				done = batching.delivered(lock.get("fence_token"))[1]
				unread = [(i, p) for i, p in unread if done.get(str(i), 0) <= first]	# another waiter delivered it meanwhile
				for i, _p in unread:
					seen.setdefault(i, now)
				facts = moot.Facts()
				fresh = [(i, p) for i, p in unread if str(i) not in done and not moot.moot(p, facts)]
				waited = [max(batching.age(p) if aged else 0, now - seen[i]) for i, p in fresh]
				hurry = any(batching.urgent(p) for _i, p in fresh)
				ends, released = None, False
				if fresh and aged and not hurry and other_after is None and lock.get("pid") == pid:
					try:	# one window with the ended agents
						ends, released = batching.posts_window(lock.get("fence_token"), time.time() - max(waited))
					except Exception as ex:
						print("wake window skipped: %s" % ex, file=sys.stderr)
				ready = (hurry or expired and bool(fresh)
				       or (released or time.time() >= ends if ends else any(w >= delay for w in waited))
				       or any(now - seen[i] >= again for i, p in unread if str(i) in done))
				if unread and ready and P.session_activity(pid, provider) != "busy" and deliver(pid, lock, unread):
					if watch:
						watch.flush()
					if lock.get("pid") == pid:
						batching.count("inbox-wait")
					return 0
			if not expired:
				time.sleep(min(1, every, max(0.05, ends - time.time())) if ends and ends > time.time() else min(1, every))
		print("nothing new; start inbox-wait again")
		if (master_lock.read_lock() or {}).get("pid") == pid:
			batching.count("inbox-wait", nothing=True)
		return 3
	finally:
		batching.beat_end()


def _advance_handled(posts, cur):
	"""Extend a contiguous acknowledgement through individually handled posts."""
	while cur < len(posts) and posts[cur].get("handled"):
		cur += 1
	return cur


def ack_matching(sender, ref, locked=False):
	"""Acknowledge matching notices after a successful master action, preserving other unread posts and their numbers."""
	if os.environ.get("SESSION_MASTER_DASHBOARD_WRITE") or not os.path.exists(master_lock.INBOX):
		return
	try:
		if not locked:
			with open(master_lock.GUARD, "a+") as g:
				locking.lock_ex(g)
				return ack_matching(sender, ref, locked=True)
		if master_lock.master_blocks(processes.session_pid(), locked=True):
			return
		recover_archive(locked=True)
		sf = PC.state_files()
		sf.heal_inbox(master_lock.INBOX)
		rows = sf.read_jsonl(master_lock.INBOX, sf.is_object)
		posts = [p or {} for _, p, _ in rows]
		cur = max(0, min(_cursor(), len(posts)))
		updated = []
		changed = False
		for i, (_, p, raw) in enumerate(rows):
			if i >= cur and p and p.get("from") == sender and not p.get("handled") and not p.get("answer_id"):
				body = str(p.get("text", ""))
				primary = re.match(r"(?:Author question |Answer for |Picture review for |Question )?(Q\d+)\b", body) if sender == "dashboard" else None
				refs = {primary[1]} if primary else set(re.findall(r"\b" + ref[0] + r"\d+\b", body))
				if ref in refs:
					previous = p.get("handled_refs")
					handled = {r for r in previous if isinstance(r, str)} if isinstance(previous, list) else set()
					handled.add(ref)
					p["handled_refs"] = sorted(handled)
					p["handled"] = refs <= handled
					posts[i] = p
					raw, changed = p, True
			updated.append(raw)
		if changed:
			sf.rewrite_jsonl(master_lock.INBOX, updated, ensure_ascii=False)
		end = _advance_handled(posts, cur)
		if end != cur:
			P.write_atomic(master_lock.CURSOR, str(end))
	except (OSError, KitError) as ex:
		print(f"Inbox auto-ack unavailable: {ex}", file=sys.stderr)


def ack(n):
	"""Advance the inbox read cursor to post number `n` (never backwards, never past the last post); master only."""
	os.makedirs(os.path.dirname(master_lock.GUARD), exist_ok=True)
	me = processes.session_pid()
	with open(master_lock.GUARD, "a+") as g:
		locking.lock_ex(g)
		owner = master_lock.master_blocks(me, locked=True)
		if owner:
			raise KitError(f"BLOCKED (master lock): inbox ack is master-only. Master is {owner}. Ask it with master.py post.")
		posts, cur = read_inbox(locked=True)
		PC.state_files().read_jsonl(master_lock.INBOX, PC.state_files().is_object)
		offset = _offset()
		cur = max(cur, min(n - offset, len(posts)))	# never over posts above N, also handled ones
		P.write_atomic(master_lock.CURSOR, str(cur))	# 10.8.1: fsync + replace_retry
	print(f"handled up to #{min(n, cur + offset)}; unread {sum(not p.get('handled') for p in posts[cur:])}")
