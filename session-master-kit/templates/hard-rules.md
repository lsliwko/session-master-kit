# HARD RULES (every session and every agent reads this first, whole)

These are never broken, whatever a task, tool, older doc or status file says. If a task seems to need breaking one, STOP that step and
report it to the master instead. Keep this list SHORT (one screen). Details live in AGENTS.md and the topic docs.
Agents: write the line `Hard rules read: docs/hard-rules.md` at the top of your status file before your first real step.

<!-- Fill in your project's rules. Examples of the kind that belong here: things that are expensive or impossible to undo, and things
     agents got wrong before. Add a rule the same day the user corrects an agent on something absolute.
     Optional tag on a rule or heading: `[for: code, test]` = only for these kinds of job (`master.py rules --list`). -->

## Output / content
1. <e.g. Generated images: only the generator's pixels; locally only stitch/scale/crop/encode. No hand fixes.>
2. <e.g. Never change public API names / serialized class names / DB migrations without asking.>

## Verification
3. User markups/feedback win over your reading; the acceptance checks in your brief must PASS before install.
4. Never install while the thing is open in a demo/app the user is looking at. Install with a backup (via the install script if the
   project has a gate).
5. Only the master runs demos and asks the user. Agents never open windows for the user.

## Repo
6. <e.g. NEVER git add/commit/push/reset/stash/branch: the user does all git.>
7. <e.g. Never read the backup folder X; never run release/publish scripts.>

## Working
8. Agents use their own build/output folder (env var, `$HOME` not `~` in env assignments); never the shared one. Keep the machine usable
   (nice, one heavy job at a time).
9. Review items for the user only in <review folder>; done items moved out.
10. Rules, pitfalls and settings you learn go into the matching docs/ HOW TO the moment they happen (not only your status file).
11. Briefs follow `templates/brief-template.md`. Reports have a JUDGEMENT CALLS section (every decision the user did not make, with the
    reason). The master reruns a key check itself before any demo or "done".
12. When master_notes is installed, sub-agents submit user-question requests via master.py q-request; only the master promotes them. The master checks `q-list --master` and uses `q-reply N "response"`, adding `--project NAME` for **Master decides**. Dashboard messages cannot replace required approvals in chat. **Topics:** reuse an existing topic of the project (`q-topic` lists them); create a new one only when none fits, never to reword or narrow one. Too many topics make the selector useless.
    Record bug fixes in the improvement ledger.
13. Report in the brief template's 6-line format (DONE/CHECKS/JUDGEMENT CALLS/RULES/QUESTIONS/COST); numbers before pictures;
    details in the status file named in your brief. Stop means stop everything (no leftover processes).
14. Every code change needs concise in-code documentation at the changed logic (comments/docstrings) explaining what it does and why, so another model can understand it from source. Update matching docs when behavior changes; commit messages and status reports do not replace source documentation.
15. The master delegates: coding, investigation, tests and reviews go to sub-agents (`python3 -I session-master-kit/master.py brief JOB --task N`, then `python3 -I session-master-kit/master.py agent-run JOB BRIEF_FILE` or the host's own sub-agent). The master plans, decides, talks to the user, installs, and looks at the key evidence before "done". It asks for concise findings; details stay in status files. Exception, logged: `python3 -I session-master-kit/master.py master-allow "why" --minutes 10`. Check: session-master-kit/plugins/master_orchestrate.py.
17. **Keep working.** At startup, whenever capacity opens, after each completion or blocker, and before stopping, the master checks `master.py t-list` and runs `master.py improvements queue` when master_notes is installed. Start the highest-priority runnable work, including linked self-improvements, without waiting for a prompt. While a decision or permission is pending, continue independent work. Respect stop requests and safety rules. Otherwise continue until no runnable work remains.
18. Before delegating, scan ready tasks for shared files or knowledge. Assign compatible tasks to one agent with `master.py brief JOB --task N,M`. Keep acceptance checks, progress and completion separate for each task.
19. Name sub-agents and their jobs after the task numbers they serve, e.g. job `t12-t14-loop`, Agent description "T12 T14 loop" (`master.py brief --task` hints when the job lacks the ids).
20. Make minimal code changes: change only the lines the task needs. No refactors, renames, reformatting, extra features or docstring rewrites in code the task does not otherwise touch; fix a bug with the smallest change that fixes it. Propose wider changes in the report and make them only after the master or user approves. New files and tests the task asks for are allowed.
21. Fix found bugs first: every bug found (audit, test, agent report, side finding) gets a fix task at once and starts before new feature work, in parallel with running jobs. Agents report every bug they see, also outside their scope. Only a stop request or a user-set priority overrides this.
22. FOLDER LAYOUT OF docs/ AND tools/, THE SAME IN EVERY PROJECT. Directly in `docs/` lie only `index.md`, `hard-rules.md`, `handover.md` and `tools.md`. Everything else goes into a folder:
    - `docs/decisions/`: the user's answers and decisions
    - `docs/task-outcomes/YYYY-MM/`: one short file per finished task: what changed, checks, what is open
    - `docs/tasks/`: task and question lists and the project's task history (master only)
    - `docs/designs/`: plans written before building
    - `docs/guides/<topic>/`: how-tos, one sub-folder per topic
    - `docs/reference/`: facts to look up, such as module maps and formats
    - `docs/performance/`: performance guides and trial results
    - `docs/agent-status/`: status files of running agents, finished ones in `archive/YYYY-MM/`
    - `docs/agent-status/briefs/`: agent briefs
    - `docs/handovers/YYYY-MM/`: old handovers
    - `docs/memory/`: lasting notes
    - `tools/agents/` (start, watch and record agents), `tools/build/`, `tools/release/`, `tools/test/`, `tools/search/`, `tools/checks/` (read-only checks), `tools/maintenance/` (clean-up, disk, repairs), `tools/jobs/T1234-short-name/` (scripts made for one task only). Nothing loose in `tools/`; each folder has a line in `docs/tools.md`.
    A project may add its own folders, each with a line in `docs/index.md` or `docs/tools.md`. New files follow this at once. Existing files move only after the user's yes, together with every link and caller; nothing is deleted in a move.
23. KEYWORDS LINE IN EVERY DOCUMENT OF docs/: `Keywords: a, b, c` directly under the title of a `.md` file (after front matter), in the
    first or second line of a `.txt` file. 5 to 10 terms a reader would type that the title does not say: other names, tool and command
    names, error texts, abbreviations; no filler, no sentences. Every new document; an existing one when it is changed.
    Check: `python3 -I session-master-kit/doc-search.py keywords --check`.
24. Every rule is enforced by a tool, a test or a script, if possible: a refusal before the action (naming the rule and the right way),
    else a hook, else a test, each tried with a planted breach. A rule names its check by path or exact command (`Check: PATH or COMMAND`) or `Check: none, WHY`.
    Check: none, a project's checks are its own.
25. Agents read the docs of their area before they change code, and use the tools named there. Docs: `python3 -I session-master-kit/doc-search.py q "question"`, then `python3 -I session-master-kit/doc-search.py section FILE "Heading"`. Code: `python3 -I session-master-kit/code-search.py q "words"`, `def NAME`, `outline FILE`, `callers NAME`. In a new project build the indexes once first: `python3 -I session-master-kit/doc-search.py index` and `python3 -I session-master-kit/code-search.py index`. Check: session-master-kit/smk/session/docs_first.py (setting `docs_first`: before an agent's first change of a code file).
