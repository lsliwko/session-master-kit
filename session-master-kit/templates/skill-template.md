---
name: handover-session-master
description: "Start a session on <project>: load the handover notes, tools and working rules, then continue from the next step. Use at the start of a new session or when the user asks to pick up the work."
---

# <project>: session start (keep this file under ~3.5k chars; it is loaded at every start)

## 1. Start steps
Work through these in order. Each step points to the file that holds the details.
1. Read `docs/hard-rules.md` in full first. Load `AGENTS.md` and `docs/handover.md` if the host has not already supplied them. Big docs: `doc-search.py q "..."` / `grep`, never whole.
2. `git status --short | head -40` (uncommitted work is normal).
3. **Verify ownership.** Follow the Claim checklist once, including the inbox, work lists and TODO. Read it with
   `python3 -I session-master-kit/doc-search.py section docs/master-handoff.md "Claim checklist"` (if missing, run `doc-search.py index` first).
   Read the whole file when handing over or closing sessions. For a question, follow the checklist and stay in its thread.
   Use `q-reply N --project NAME "RESPONSE"` to reassign or `q-reopen N "details?"` to follow up. Keep required chat and picture approvals.
4. Generate each brief with `master.py brief JOB`. The hook checks for hard rules. Name agents after their tasks (job `t12-t14-loop`, Agent description "T12 T14 loop").
5. Tell the user in 2-3 lines where things stand and what is next. Follow the Work cycle in `docs/master-handoff.md` for pending tasks and self-improvement notes. Group compatible tasks in one brief and keep starting runnable work without waiting for a prompt.

## 2. Tools (one line each; the full list lives in the tools doc, search it)
- <build / test / lookup tools of the project>
- Before `t-add`: if a request touches a task that is not started, extend it with `master.py t-amend N "..."`; add a task only when that one is running or done.
- Master: `session-master-kit/master.py` (claim, who, post, inbox, brief, q-add/q-list, t-list, status-all, procs, start-load).

## 3. Rules (all in AGENTS.md + docs/hard-rules.md)
- <git rule, publish rule, "ask when unsure">
- **Handover:** after any major change REWRITE `docs/handover.md` (replace; <= ~60 lines / 5k chars; `templates/handover-template.md`).
  New learnings go into the matching docs HOW TO at the moment they happen.
