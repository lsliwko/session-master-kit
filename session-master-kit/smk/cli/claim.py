"""The claim command and its start-up lines."""
import os

from smk.agents import closing
from smk.agents import hints
from smk.agents import overview
from smk.agents import results
from smk.agents import unregistered
from smk.session import handover
from smk.session import home
from smk.session import inbox
from smk.session import master_lock
from smk.session import services
from smk.base import signals
from smk.upkeep import facts
from smk.upkeep import ignored_values
from smk.session.home import P
from smk.base.flat import submod as _submod


def claim(name):
	"""Make the calling session the master under `name` (take_lock) and print the start-up hints
	(older sessions, unread inbox, adopted processes, statistics)."""
	me, start, prov, prev = master_lock.take_lock(name)
	facts.note(home.STATE, facts.RESTARTS, {"what": "master", "name": name, "pid": me, "fence": master_lock.current_fence_token()})
	ignored_values.show(home.CONFIG, home.STATE)
	for p in prev:
		# a resumed/restarted session keeps its pid but ListAgents may show it under ANOTHER name than the one it claimed with; match it by pid/socket (cross-session messages show from="uds:<socket>"), archive it by session id.
		title = P.session_title(p.get("pid"), p.get("provider") or P.DEFAULT_PROVIDER) or p.get("title") or ""
		shown = f"'{title}' (claimed as '{p['name']}')" if title and title != p["name"] else f"'{p['name']}'"
		if title:
			ids = f"; message it as '{title}' (the name the session list shows)" + (f"; messaging socket {p['socket']}" if p.get("socket") else "")
		elif p.get("socket"):
			ids = f"; messaging socket {p['socket']} (= the from=\"uds:...\" of its messages; its session-list name may differ from '{p['name']}')"
		else:
			ids = f"; its session-list name may differ from '{p['name']}': match it by pid"
		arch = f"; archive target session id {p['session_id']}" if p.get("session_id") else ""
		print(f"older session still alive: {shown} pid {p['pid']}{ids}{arch} -> tell it you are master; close it via "
		      + home.msg("older_session_close", pid=p["pid"]))
	posts, cur = inbox.read_inbox()
	unread = sum(not p.get("handled") for p in posts[cur:])
	if unread and not os.environ.get("MASTER_NO_INBOX_HINT"):	# a caller that prints the inbox block itself sets it
		print(f"INBOX: {unread} unread post(s) -> master.py inbox")
	_submod("ledger").print_unhandled_answers()
	live = overview.adopt(name)
	if live:
		print(f"ADOPTED {len(live)} running process(es)/agent(s) -> `master.py procs`; watch: Bash run_in_background `master.py proc-wait`")
	for line in services.take_over("claim"):	# programs the master owns: restarted from this session when a former master started them
		print(line)
	unregistered.unreg_lines(claim_view=True)
	_submod("handover").auto_refresh()
	handover.handover_stale_line()
	handover.start_load_line()
	_submod("maintenance").hook_warning_line()
	try:	# folders a project misses and changed kit files: reported, never written
		for line in _submod("install_check").report_lines(home.PROJECT_RECORD):
			print(line)
	except Exception as ex:
		print("Kit file and folder check: unavailable (%s)" % ex)
	# A damaged plugin record or an inaccessible folder must not interrupt takeover.
	try:
		from smk.pluginhost import drift
		drift.claim_line(home.PROJECT, home.KIT_DIR, home.CONFIG, home.STATE)
	except (OSError, ValueError, TypeError, AttributeError) as ex:
		print("Project plugin drift: unavailable (%s)" % ex)
	_submod("machine_runs").register(name, me, start, prov)	# for the masters of other projects on this machine
	other = _submod("machine_runs").other_masters_line()
	if other:
		print(other)
	try:
		from smk.jobqueue import cli as queue_cli
		line = queue_cli.claim_line()
		if line:
			print(line)
	except Exception as ex:
		print("Agent jobs in the queue: unavailable (%s)" % ex)
	lessons_claim_lines()	# 9.6.0: close-status hints, context-cap check, build hint
	signals.show("claim")	# 9.10.0: plugin claim lines (load problems: stderr, printed by main)
	if os.environ.get("MASTER_NO_STATS") != "1":
		results.run_stats(["brief"])	# 9.1.0: record the token statistics of the newest session + its agents (best effort)


def lessons_claim_lines():
	"""claim: 9.6.0 lines (each best effort)."""
	for fn in (lambda: closing.close_lines(claim_view=True), hints.context_cap_line, hints.build_hint, _submod("ledger").ledger_hint, hints.tier_question_lines,
	           lambda: [print(line) for line in _submod("ledger").copies_lines(compare=True)]):
		try:
			fn()
		except (Exception, SystemExit):
			pass
