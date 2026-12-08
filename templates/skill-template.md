---
name: handover-<project>
description: "Start a session on <project>: load the handover notes, tools and working rules, then continue from the next step. Use at the start of a new session or when the user asks to pick up the work."
---

# <project>: session start (keep this file under ~3.5k chars; it is loaded at every start)

## 1. Start steps
1. `CLAUDE.md` auto-loads `AGENTS.md` + `docs/handover.md`; don't read them twice. Big docs: `doc-search.py q "..."` / `grep`, never whole.
2. `git status --short | head -40` (uncommitted work is normal).
3. **You are the master session.** Read ONLY the checklist: `python3 -I tools/session-master/doc-search.py section docs/master-handoff.md "Claim checklist"`
   (whole file only when handing over or closing sessions; "no such section" -> run `doc-search.py index` first).
4. **Hard rules:** read `docs/hard-rules.md` whole. Every agent brief comes from `master.py brief JOB` (it names the hard rules; a hook enforces it).
5. Open work: `python3 -I tools/session-master/todo-open.py` (todo file without AUDIT lines and done items), `master.py t-list`, `master.py q-list`, `master.py status-all`.
6. Tell the user in 2-3 lines where things stand and what is next ("Next" in the handover); then continue.

## 2. Tools (one line each; the full list lives in the tools doc, search it)
- <build / test / lookup tools of the project>
- Master: `tools/session-master/master.py` (claim, who, post, inbox, brief, q-add/q-list, t-list, status-all, procs, start-load).

## 3. Rules (all in AGENTS.md + docs/hard-rules.md)
- <git rule, publish rule, "ask when unsure">
- **Handover:** after any major change REWRITE `docs/handover.md` (replace; <= ~60 lines / 5k chars; `templates/handover-template.md`).
  New learnings go into the matching docs HOW TO at the moment they happen.
