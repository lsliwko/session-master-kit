# Master session lock, handoff, inbox, registry (master only; agents do not read this)

Normal session start: read only "Claim checklist" (`python3 -I session-master-kit/doc-search.py section docs/master-handoff.md "Claim checklist"`,
or the first ~25 lines). Read the whole file when you hand over, close an old session, or something in the checklist is unclear.
Keep the checklist SHORT (~1.5k chars): it is read at every session start.

## Claim checklist
1. `python3 -I session-master-kit/master.py claim <session-name>`. It lists older live
   sessions, unread inbox posts (`master.py inbox`, act, `ack N`), registered processes/agents, UNREGISTERED/NO STATUS LINE files,
   HANDOVER STALE / HANDOVER TOO BIG, the start-load size, CONTEXT CAP hook state and "compile now".
   If `who` reports `UNKNOWN` (exit 4), preserve the lock and retry with host process access. Never substitute the CLI PID.
2. Start `master.py proc-wait` with Bash `run_in_background` (wakes you when a process ends or an agent's session dies).
3. `ListAgents`; `SendMessage` (notify_when_idle) every busy older peer: "<name> is master now: finish your running agents, results into
   their status files, start nothing new, no handover rewrite, no shared build, no demos; when your last agent finishes send me a 3-5
   line summary and go idle". Note their agents in the handover "Running" as "owned by <session>".
4. A peer is idle and its summary arrived: `session-procs.py <PID>` exit 0 -> archive the session. "SAFE TO CLOSE THIS TAB" only when
   nothing it started is still running. Non-master sessions: `master.py who --me <name>` before every report; `master.py post` + SendMessage.
5. Then: hard rules file (whole), `todo-open.py`, `master.py t-list` / `q-list`, handover "Next".

## Reference (read whole when handing over or closing sessions)
<!-- Move the long details here: lock mechanics, handoff steps, inbox rules, registry, closing old sessions. -->
