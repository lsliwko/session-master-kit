# Agent brief template

Generate each brief with `master.py brief JOB [--model M]`, fill all sections including 1–4 and use the registered job name.
For isolated edits, add `--copy [SOURCE]`. Keep the copy path, source and merge instructions. Inspect the changes, resolve conflicts and rerun tests.
- **Native Agent.** `brief-launch JOB` includes `brief-check JOB`, checks the launch hook and reconciles registration. Follow the project's `launch_preference` when available. Without one, Codex defaults to a fresh native agent and other providers, including Claude, default to Auto. An explicit Auto gives no hint for any provider, so the host decides. In Codex, pass the self-contained `tool_input.prompt` as the `spawn_agent` message and use the recommended `fork_turns` value. In Claude Code, pass `tool_input` to `Agent`. Use a foreground process if the requested native tool or context is unavailable. The host's `agent-hook` can update the same entry.
- **Foreground provider.** After required brief checks, use `agent-run JOB FILE --task N --kind K`. It handles registration and eligible completions. See INSTRUCTIONS.md for run records and exceptions.

**Token rules (save tokens, keep decision quality):**
- MODEL: Choose `mid` for implementation and reviews, `light` for read-only lookups and mechanical sweeps.
  Reserve `top` for complex coding, and `deep` for architecture, design and demanding investigations.
  Registered top/deep agents need an existing `--task N` and a specific `--model-reason "why"` (20–500 characters).
  Use `--provider P` when the target differs from the master. The task history records each justification.
- ONE OWNER AGENT PER JOB while its feedback loop lasts: send the user's next correction to that agent (SendMessage) while its history is
  below the brief's context limit and the job is the same. Start a fresh agent after a handoff, when orphaned, or for a different job.
- Start agents as soon as each has its own copy or a disjoint claimed file set and resource limits allow it. For edits in the
  shared tree, claim the paths with `master.py lock-files JOB PATH...`. Send follow-up edits for a held file or asset to its
  owner. If another job must wait, name the file and owner in the handover or the `t-block` reason.
- NUMBERS FIRST: run the numeric/automatic checks before looking at pictures or output; look only at flagged parts (small crops, short
  diffs), never whole large outputs at full size.
- EXPENSIVE AGENTS: the top model keeps the DECISIONS (what to change, which result is acceptable, what to ask the user); repeated MEASURING loops (verify scripts, seam/lint checks, re-running a check after each tweak, contact sheets) go to a mid-tier helper agent that reports numbers only. One owner per job still applies.
- Short HOW TOs: each topic doc starts with a short rule list (<= ~60 lines), details below; briefs say "read the HOW TO section, grep the
  details for your topic".
- **Batch user messages, debounced per group:** when a user message arrives that will be forwarded to an agent (or acted on), wait 20 s; every further RELATED message (same agent/job/topic) RESETS that group's 20 s timer; when 20 s pass with no new related message, send the whole group as ONE message. Each group has its own timer (an unrelated message starts its own group and never delays or resets another group). Urgent stop/cancel messages go out at once.
- For manual completion use `master.py agent-done AGENT --tokens N --model M --kind K` (N from the completion notice).
  Keep external run IDs with `--run-id ID`. Check usage with `master.py tokens`. Review sections 2–3 separately before closing the task.

```
<Project> repo <absolute path>.
0. RULES: Read docs/hard-rules.md first (whole) and write `Hard rules read: docs/hard-rules.md` at the top of your status file.
   Keep refactors, reformatting and docstring rewrites outside the job unless requested.
   Report every bug you see, also outside your scope: found bugs are fixed first.
   Run test suites and other long commands in the foreground with a timeout long enough for them; a command started in the background is waited for until the host's completion notice. Never poll with sleep and never leave sleep watchers running. Send the final report exactly once.
   Use the project’s shared indexes for each new topic or symbol. Run `python3 -I` with
   `session-master-kit/doc-search.py` (`q`, `section`) or `session-master-kit/code-search.py` (`q`, `callers`, `def`, `outline`, `uses`, `hier`).
   A document you write or change below docs/ (`.md`, `.txt`) gets a `Keywords: a, b, c` line under its title: 5 to 10 terms the
   title does not say. Check: `python3 -I session-master-kit/doc-search.py keywords --check FILE`.
   Run the affected `index` command after edits and rerun a focused query.
   Tests with a temp repo set `CLAUDE_RAG_DIR` to a temp folder.
   Then read: <the matching HOW TO(s); earlier status files of this job/area>.
   Status file: docs/agent-status/<job>-<yyyymmdd>.md. Log as you go: one dated line per milestone (`- YYYY-MM-DD HH:MM what`;
   numbers, decisions). When you finish, the LAST line of the status file is `STATUS: DONE` (or `STATUS: FAILED <why>`): the
   master's registry marks you done from it (master.py procs/proc-wait/status-all). While you wait for a shared machine or another
   job, write `STATUS: WAITING <what>` (no stall alarm); `STATUS: RUNNING` ends the wait.

   Messages between you and the master: a message of the master counts (the brief stays valid unless it changes it); how it
   reaches you is said at the top of your run. To ask: `python3 -I session-master-kit/master.py post --from <job> "QUESTION: ..."`
   (or "BLOCKED: ..."), then go on with the work that does not depend on the answer.

1. USER'S WORDS (verbatim, with date; screenshots / marked pictures / feedback files by path):
   "<exact quote>"  (<paths>)

2. GOAL in one sentence + what DONE looks like.
   Design before coding. For large work, plan two ordered steps or two jobs so design precedes implementation.
   After the first focused reads, save an early draft of the deliverable or findings in the WORK DIR or an authorized output file before reading broadly.
   Answer open judgement calls before implementation and record them in the brief.
   Name the <file paths and line ranges to read or edit>.

3. ACCEPTANCE CHECKS (commands + pass thresholds; all must pass; paste the result lines into the status file):
   - <check command>  -> <threshold>
   - <test names and commands> -> all green
   - <steps in the running program and expected result, where applicable>
   - <visual/quality check: what to look at, at what zoom>
   - <acceptance check the master reruns and result to inspect>

   STOP AFTER: the acceptance checks above and the final status report. Report any unrun checks there.

3a. STOP POINT (optional; delete this field when unused): <an assumption this job rests on>. MEASURE it first (<how>). If the measurement contradicts it, stop
   BEFORE the costly part and report the measurement + options to the master as a question: (a) ... (b) ... (c) ..., cost of each,
   default (what a bare OK means). Label every option, the default too.

4. OUT OF SCOPE (do not touch): <other files/areas, things other agents work on>.
   PRODUCT ACCURACY RULE (screenshots, demos, marketing material): show only what a real user can do in the real product; never
   add test data, test abilities/items, cheats or fake states to get a better picture. If the wanted shot is impossible without one,
   stop and put it under QUESTIONS (or, if you still did it, name it in JUDGEMENT CALLS).

5. INSTALL: <only via the install script / with backup>; never while the user has it open. No demo. Budget: <$ / none>.

6. ENV: WORK DIR <absolute path of $HOME/.cache/<project>/agents/<job>> (full job name; the master creates it before launch;
   the stall check watches it); <OWN_CACHE_VAR>=that dir; never the shared output folder; nice -n 20; one heavy job
   at a time. For one long test command use `python3 -I session-master-kit/master.py heavy run -- COMMAND` (benchmarks use
   `heavy run --quiet -- COMMAND`). It queues across projects, releases the slot and returns the command status. Keep load limits.
   For several commands, acquire a slot with `heavy start --what TEXT` (optional `--wait SECONDS`) and release it with `heavy end`.
   Review items only for the user into <review folder>/<job>/.
   PITFALL: source edits go through the Edit tool. Use scripted rewrites only for byte-safe data files.

   COMMON REVIEW FAULTS (jobs that write code; check each before you report):
   - Plant a fault in each new line and guard; a test must fail.
   - Try odd input: letter case, links, spaces, empty, huge, other encodings.
   - Try an unreadable, damaged, full or locked file; the rest must go on.
   - Check each sentence of docs, messages and change log against a run.
   - Check and write under one lock; try two processes at once.
   - Stop it between any two steps; the next start must finish or undo.
   - Run it on the data, settings and installed files of the version before.
   - Before a remove or overwrite, check that the target is yours.
   - See each new test fail on the old code; do not mock what it checks.

7. REPORT: exactly this 6-line format, one line each, no extra prose (details go into the status file):
   DONE: <what changed / installed, files>
   CHECKS: <acceptance results with numbers>
   JUDGEMENT CALLS: <every decision the user did not make (feedback ignored, things moved, rules interpreted, defaults kept) + reason>
   RULES: <hard rules read; any rule broken: which, why>
   QUESTIONS: <for the user, numbered; with no question write exactly `QUESTIONS: none`, nothing else on the line>
   Give labelled options (a)/(b), the default for a bare "OK" and any picture paths. With master_notes enabled use
   `master.py q-request --title TITLE --text TEXT --from JOB --provider P` with `--option TEXT` per choice and `--default a` for option (a).
   Otherwise include the structured request here and post it to the master. Never write the question ledger.
   Only the master promotes or dismisses requests, adds questions (`q-add --default` and `--picture PATH` per picture), replies and assigns **Master decides**.
   Keep explicit picture approvals and required chat approvals.
   COST: <paid API calls / $; or none>
   Rules/pitfalls learned -> the HOW TO now.
8. MODEL: <mid | light | top | deep> (default mid for implementation and reviews).
```

## Master side (before any demo or "done" to the user)
- Rerun at least one key acceptance check yourself and look at the result (picture, output, diff) - never relay "passed" unchecked.
- Read the JUDGEMENT CALLS against the user's words; anything doubtful -> ask the user (numbered questions).
- When the user finds a problem a check missed: fix the CHECK the same day (stricter rule), not only the result.
- Agent orphaned (its session died) or resumed 2-3 times already -> a FRESH agent with this template, pointing at the status file.

## Reviewer agent (big or risky jobs only, e.g. whole regenerations)
```
Read docs/hard-rules.md first (whole). You review, you change nothing. Job: <job>, status file <path>.
For a review of code, read session-master-kit/templates/review-strict.md and follow it.
User's words: "<quote>". Check the installed result against them and against the hard rules: look at the output closely (zoomed crops /
diffs / test runs), read the status file's steps for forbidden steps, rerun the acceptance checks. Report 5-10 lines: PASS/FAIL per
point with evidence (coordinates, numbers, file:line).
STOP AFTER: the acceptance checks and review report.
```
