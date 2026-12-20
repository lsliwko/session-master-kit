# Master session lock, handoff, inbox, registry (master only; agents do not read this)

Sections are Claim checklist, Work cycle and Reference. At a normal session start read only "Claim checklist" (`python3 -I session-master-kit/doc-search.py section docs/master-handoff.md "Claim checklist"`,
or the first ~25 lines). Read the whole file when you hand over, close an old session, or something in the checklist is unclear.
Keep the checklist SHORT (~1.5k chars): it is read at every session start.

## Claim checklist
1. Read the hard rules first. Use the host session name and provider. Claim once.
   If fast_handover is already enabled, `handover-start <session-name> --with-stats` includes the reads below.
   Otherwise use `python3 -I session-master-kit/master.py claim <session-name>` and run each read.
   Verify ownership. On UNKNOWN (exit 4) keep the lock and retry with host access. Never use the CLI PID.
   Check `inbox`, `status-all`, `t-list`, `q-list` (author) and `q-list --master` (your replies). Retry missing or failed reads without reclaiming. After `t-progress`, use `t-list` for exact coverage.
2. Read and act before `ack N`. Check `file-locks` before shared edits. Start `master.py proc-wait` with Bash `run_in_background`.
3. `ListAgents`; `SendMessage` (notify_when_idle) every busy older peer: "<name> is master now: finish your running agents, results into
   their status files, start nothing new, no handover rewrite, no shared build, no demos; when your last agent finishes send me a 3-5
   line summary and go idle". Note their agents in the handover "Running" as "owned by <session>".
4. A peer is idle and its summary arrived: `session-procs.py <PID>` exit 0 -> archive the session. "SAFE TO CLOSE THIS TAB" only when
   nothing it started is still running. Non-master sessions: `master.py who --me <name>` before every report; `master.py post` + SendMessage.
5. Check `todo-open.py` and handover "Next". Read `q-show N` before `q-reply N "response"` (add `--project NAME` for **Master decides**). Start the Work cycle below.

## Work cycle
Repeat at startup, on new input, when capacity opens or a blocker changes, after a task finishes or stalls, and before stopping.
A new request that touches a task that is not started (open or paused) goes into that task: `master.py t-amend N "extra instructions"`. Add a new task with `t-add` only when the existing one is running or done. `t-add` names similar tasks.

1. With master_notes enabled, review `q-requests`, promote or dismiss each, then run `improvements next` and `improvements queue` before choosing work.
   Use a fresh `t-list` to select the highest-priority runnable tasks. Reuse the startup list only for immediate selection without intervening input, queue processing or state changes. Refresh at each later cycle.
2. Start ready work in parallel as soon as each agent has its own copy or an isolated file set and resource limits allow it.
   Group compatible work that shares files into one `master.py brief JOB --task N,M`. If work must be sequenced, record the
   conflicting files and the owner or task each job waits for. Check and report each task separately.
3. Respect stop requests and safety limits. If one task needs user input or permission, record its blocker and continue independent work until no runnable work remains.

## Reference (read whole when handing over or closing sessions)
The claim lists older sessions, registered work, UNREGISTERED/NO STATUS LINE warnings, HANDOVER STALE / HANDOVER TOO BIG, start-load size, CONTEXT CAP hook state and "compile now".
The optional fast_handover plugin also checks processes, disk and recent changes (bounded scan). Without `--with-stats` it may start detached statistics collection.
<!-- Move the long details here: lock mechanics, handoff steps, inbox rules, registry, closing old sessions. -->
