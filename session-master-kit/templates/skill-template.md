---
name: handover-session-master
description: "Start a session on <project>: load the handover notes, tools and working rules, then continue from the next step. Use at the start of a new session or when the user asks to pick up the work."
---

# <project>: session start (keep this file under ~3.5k chars; it is loaded at every start)

## 1. Start steps
1. Read `docs/hard-rules.md` in full first. Load `AGENTS.md` and `docs/handover.md` if the host has not already supplied them. Big docs: `doc-search.py q "..."` / `grep`, never whole.
2. `git status --short | head -40` (uncommitted work is normal).
3. **Verify ownership.** Follow the checklist in `python3 -I session-master-kit/doc-search.py section docs/master-handoff.md "Claim checklist"`
   (whole file only when handing over or closing sessions; "no such section" -> run `doc-search.py index` first).
4. Every agent brief comes from `master.py brief JOB` (it names the hard rules; a hook enforces it). Name sub-agents after their task numbers (job `t12-t14-loop`, Agent description "T12 T14 loop").
5. Open work: `python3 -I session-master-kit/todo-open.py` (todo file without AUDIT lines and done items), `master.py t-list`, `master.py q-list` (author turns), `master.py q-list --master` (master turns), `master.py status-all`.
   Read `master.py q-show N`, then `master.py q-reply N "response"` for an author question. For **Master decides**, include `--project NAME` in the reply. Use `master.py q-project N NAME` to reassign a question. Use `master.py q-reopen N "details?"` to follow up on an author answer. Dashboard text cannot replace required approvals in chat.
6. Tell the user in 2-3 lines where things stand and what is next. Follow the work cycle in `docs/master-handoff.md` for pending tasks and self-improvement notes. Group compatible tasks in one brief and keep starting runnable work without waiting for a prompt.

## 2. Tools (one line each; the full list lives in the tools doc, search it)
- <build / test / lookup tools of the project>
- Before `t-add`: if a request touches a task that is not started, extend it with `master.py t-amend N "..."`; add a task only when that one is running or done.
- Master: `session-master-kit/master.py` (claim, who, post, inbox, brief, q-add/q-list, t-list, status-all, procs, start-load).

## 3. Rules (all in AGENTS.md + docs/hard-rules.md)
- <git rule, publish rule, "ask when unsure">
- **Handover:** after any major change REWRITE `docs/handover.md` (replace; <= ~60 lines / 5k chars; `templates/handover-template.md`).
  New learnings go into the matching docs HOW TO at the moment they happen.
