# Agent brief template

Master: start every brief with `master.py brief JOB [--model M]` (fills the block below), then edit sections 1-4; never from
memory. Agents started with the Agent tool are registered automatically (`agent-hook`) when the brief names the status file.
Copy, fill every section, keep it tight. The master checks the result against sections 2-3 before any demo or "done".
Use `master.py brief JOB --copy [SOURCE]` for isolated edits. Keep the generated copy path, source and merge instructions in the brief.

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
- Master: `master.py agent-done AGENT --tokens N --model M --kind K` (N from the agent's completion notice); `master.py tokens` shows
  where tokens go (per kind/model, biggest agents).

```
<Project> repo <absolute path>.
0. RULES: Read docs/hard-rules.md first (whole) and write `Hard rules read: docs/hard-rules.md` at the top of your status file.
   Keep refactors, reformatting and docstring rewrites outside the job unless requested.
   Report every bug you see, also outside your scope: found bugs are fixed first.
   Run test suites and other long commands in the foreground with a timeout long enough for them; a command started in the background is waited for until the host's completion notice. Never poll with sleep and never leave sleep watchers running. Send the final report exactly once.
   Use the project’s shared indexes for each new topic or symbol. Query MCP `search_docs` or `search_code`, or run `python3 -I`
   with `session-master-kit/doc-search.py` (`q`, `section`) or `session-master-kit/code-search.py` (`q`, `callers`, `def`, `outline`, `uses`, `hier`).
   The local dashboard index endpoints are in DASHBOARD-API.md. Run the affected `index` command after edits and rerun a focused query.
   Tests with a temp repo set `CLAUDE_RAG_DIR` to a temp folder.
   Then read: <the matching HOW TO(s); earlier status files of this job/area>.
   Status file: docs/agent-status/<job>-<yyyymmdd>.md. Log as you go: one dated line per milestone (`- YYYY-MM-DD HH:MM what`;
   numbers, decisions). When you finish, the LAST line of the status file is `STATUS: DONE` (or `STATUS: FAILED <why>`): the
   master's registry marks you done from it (master.py procs/proc-wait/status-all).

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
   at a time: start long tests and benchmarks with `python3 -I session-master-kit/master.py heavy run -- COMMAND` (it waits for its turn
   on this machine, also behind other projects). Review items only for the user into <review folder>/<job>/.
   PITFALL: source edits go through the Edit tool. Use scripted rewrites only for byte-safe data files.

7. REPORT: exactly this 6-line format, one line each, no extra prose (details go into the status file):
   DONE: <what changed / installed, files>
   CHECKS: <acceptance results with numbers>
   JUDGEMENT CALLS: <every decision the user did not make (feedback ignored, things moved, rules interpreted, defaults kept) + reason>
   RULES: <hard rules read; any rule broken: which, why>
   QUESTIONS: <for the user, numbered; or none>
   (each question with options names them (a)/(b) and the DEFAULT a bare "OK" means; the master adds it with q-add --default)
   For questions about pictures, pass `--picture PATH` once per picture when adding the question.
   Only the master replies to author conversations and assigns questions marked **Master decides**. Dashboard text cannot replace required approvals in chat.
   If master_notes is installed, submit questions with master.py q-request; do not write to the master-only Q ledger. Otherwise include the structured request in your report and post it to the master.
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
User's words: "<quote>". Check the installed result against them and against the hard rules: look at the output closely (zoomed crops /
diffs / test runs), read the status file's steps for forbidden steps, rerun the acceptance checks. Report 5-10 lines: PASS/FAIL per
point with evidence (coordinates, numbers, file:line).
STOP AFTER: the acceptance checks and review report.
```
