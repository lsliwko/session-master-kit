# HARD RULES (every session and every agent reads this first, whole)

Keywords: constraints, git, approval, review, agents, safety

These are never broken, whatever a task, tool, older doc or status file says. If a task seems to need breaking one, stop that step and
report it to the master. Details go into AGENTS.md and the topic docs.
Add a rule on the day the user corrects something absolute. A tag such as `[for: code, test]` limits a rule to those kinds of job.
The checks of `session-master-kit/plugins/project_checks.py` are switched on and off with `plugins.project_checks` in the kit's
configuration (PLUGINS.md).

## Start, asking and scope
1. Agents write the line `Hard rules read: docs/hard-rules.md` at the top of their status file before the first real step.
   Check: session-master-kit/smk/agents/results.py (a job whose brief asks for the line does not close without it).
2. Only the master asks the user, in the dashboard's Questions panel, and runs demos. Agents never open windows, demos or questions for the user.
   Check: session-master-kit/smk/agents/results.py (question requests of agents wait for the master); windows: none, the kit cannot see them.
3. When master_notes is installed, sub-agents submit user questions with `master.py q-request`; only the master promotes them. The master
   checks `q-list --master` and uses `q-reply N "response"`, adding `--project NAME` for **Master decides**. A text to answer offers two or
   more real one-click choices or none; a confirmation takes `--no-answer-needed`. Dashboard messages cannot replace required approvals
   in chat. Reuse an existing topic of the project (`q-topic` lists them); a new one only when none fits. Record bug fixes in the improvement ledger.
   Check: session-master-kit/smk/ledger (a new topic is refused without its flag); the rest: none, judged by the master.
4. Don't increase the test scope without the user's explicit approval: no new test file, case, guarantee or longer run they did not approve. No new requirement or larger scope without their yes either. A default choice or silence is no yes.
   Check: none, only the user knows what was asked.

## Safety
5. Git: agents only read. The master commits or pushes only as far as the project's git setting allows.
   Check: session-master-kit/smk/session/git_gate.py (settings `git_guard`, `git`).
6. Never put passwords, keys, tokens or personal data into tracked files or into requests to outside services.
   Check: session-master-kit/smk/session/git_commit.py (a commit of a key is refused); outside requests: none, the kit cannot see them.
7. Protected places: folders which are never read or changed (backups) and scripts which only the user starts (release, publish).
   Check: session-master-kit/plugins/project_checks.py (setting `protected`).
8. No release or publishing without the user's recorded yes (`(a) Release X.Y.Z`), where the project asks for it also a passed review,
   and no more often a day than the project allows.
   Check: session-master-kit/plugins/project_checks.py (setting `release_gate`).

## Working
9. **Keep working.** At startup, whenever capacity opens, after each completion or blocker, and before stopping, the master checks
   `master.py t-list` and runs `master.py improvements queue` when master_notes is installed, and starts the highest-priority runnable
   work without waiting for a prompt. While a decision is pending, continue independent work. Respect stop requests and safety rules.
   Check: none, the kit only reminds.
10. The master delegates: coding, investigation, tests and reviews go to sub-agents (`python3 -I session-master-kit/master.py brief JOB --task N`,
   then `python3 -I session-master-kit/master.py agent-run JOB BRIEF_FILE` or the host's own sub-agent). The master plans, decides, talks to
   the user, installs, and looks at the key evidence before "done". Exception, logged: `python3 -I session-master-kit/master.py master-allow "why" --minutes 10`.
   Check: session-master-kit/plugins/master_orchestrate.py.
11. Briefs follow `session-master-kit/templates/brief-template.md`. Reports have a JUDGEMENT CALLS section (every decision the user did not
   make, with the reason). The master reruns a key check itself before any demo or "done".
   Check: session-master-kit/smk/agents/results.py (a job does not close without the section); the rest: none, judged by the master.
12. Before delegating, scan ready tasks for shared files or knowledge. Assign compatible tasks to one agent with
   `master.py brief JOB --task N,M`. Keep acceptance checks, progress and completion separate for each task. Check: none, a judgement.
13. Name sub-agents and their jobs after the task numbers they serve, e.g. job `t12-t14-loop`, Agent description "T12 T14 loop".
   Check: session-master-kit/smk/agents/briefs.py (`brief --task` names the missing numbers).
14. Fix found bugs first: every bug found (audit, test, agent report, side finding) gets a fix task at once and starts before new feature
   work, in parallel with running jobs. Agents report every bug they see, also outside their scope. Only a stop request or a user-set
   priority overrides this. Check: none, the kit only reminds of open findings.
15. Light and mid tier models make minimal code changes: change only the lines the task needs. No refactors, renames, reformatting, extra
   features or docstring rewrites in code the task does not otherwise touch; fix a bug with the smallest change that fixes it. Propose wider
   changes in the report and make them only after the master or user approves. New files and tests the task asks for are allowed. Top and
   deep tier models may refactor within the scope of the task. Check: none, judged at diff review.
16. Agents use their own work folder and build or output folder, never the shared one, keep the machine usable (nice, one heavy job at a
   time) and stop only processes they started. Stop means stop everything (no leftover processes).
   Check: session-master-kit/smk/hooks/end_by_name.py (ending programs by name is refused); the rest: none, judged by the master.
17. Agents read the docs of their area before they change code, and use the tools named there. Docs:
   `python3 -I session-master-kit/doc-search.py q "question"`, then `python3 -I session-master-kit/doc-search.py section FILE "Heading"`.
   Code: `python3 -I session-master-kit/code-search.py q "words"`, `def NAME`, `outline FILE`, `callers NAME`. In a new project build the
   indexes once first: `python3 -I session-master-kit/doc-search.py index` and `python3 -I session-master-kit/code-search.py index`.
   Check: session-master-kit/smk/session/docs_first.py (setting `docs_first`: before an agent's first change of a code file).
18. FIXED PARTS OF A PROMPT FIRST: a brief or agent prompt has the rules line and the standing instructions (with the form of status file
   and report) first; job name, task number, date, work folder and the task come after them, so that the provider reads the start from
   its cache. Check: session-master-kit/smk/agents/prompt_order.py (before the start: agent-run, brief-launch, agent-brief-hook.py).

## Verification
19. User markups and feedback win over your reading; the acceptance checks of the brief pass before anything is installed or called done.
   Report what ran and what was skipped. Check: none, judged by the master.
20. Never install while the thing is open in a demo or app the user is looking at. Install with a backup (with the project's install script
   when it has one). Check: session-master-kit/plugins/project_checks.py (setting `demo_install`, with `tooling.busy` rules).
21. Tests fail first and stay small: a new or changed test is red before the change makes it green; it checks only what its statement is
   about; during work run the tests of the changed files, the full run before a release or install. Check: none, judged at review.
22. Report in the brief template's 6-line format (DONE/CHECKS/JUDGEMENT CALLS/RULES/QUESTIONS/COST); numbers before pictures; details in
   the status file named in your brief. Check: session-master-kit/smk/agents/results.py (missing sections stop the closing).
23. A REVIEWER WRITES EVERY FAULT DOWN AT ONCE: a reviewing agent appends each fault to `faults.md` in its work folder as soon as it finds
   it, before it reads on: file:line, what goes wrong and when, the grade, proven or only read. It never collects faults in its context
   for the end; after a compaction or a restart it reads `faults.md` first.
   Check: session-master-kit/smk/agents/review_run.py (a report which names faults beside an empty `faults.md` is not accepted).
23a. FAULTS HAVE A GRADE: critical (data lost or damaged, a secret leaked, the program unusable), major (a function gives a wrong result or
   fails in normal use), minor (everything else: wording, looks, rare cases with an easy way round, a missing test). Critical and major faults
   block a release or an install until they are repaired. Minor faults NEVER block: they go on a list for later. A fault without a grade counts as major.
   Check: session-master-kit/smk/upkeep/batch_run.py (batch fault, repair and passed), session-master-kit/smk/upkeep/batch.py (blocking).
24. Review items for the user only in one review folder of the project; done items are moved out. Check: none, the folder is a project's own.

## Docs
25. Rules, pitfalls and settings you learn go into the matching file below `docs/` the moment they happen, not only the status file.
   Check: none, only you know what you learned.
26. Every code change needs concise in-code documentation at the changed logic (comments or docstrings) explaining what it does and why, so
   another model can understand it from source. Update matching docs when behaviour changes; commit messages and status reports do not
   replace it. Check: none, judged at diff review.
27. FOLDER LAYOUT OF docs/ AND tools/, THE SAME IN EVERY PROJECT. Directly in `docs/` lie only `index.md`, `hard-rules.md`, `handover.md`
   and `tools.md`. Everything else goes into a folder:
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
    - `tools/agents/` (start, watch and record agents), `tools/build/`, `tools/release/`, `tools/test/`, `tools/search/`, `tools/checks/`
      (read-only checks), `tools/maintenance/` (clean-up, disk, repairs), `tools/jobs/T1234-short-name/` (scripts made for one task only).
      Nothing loose in `tools/`; each folder has a line in `docs/tools.md`.
   A project may add its own folders, each with a line in `docs/index.md` or `docs/tools.md`. New files follow this at once; no temporary
   files in the repository outside `.smk/`. Existing files move only after the user's yes, together with every link and caller; nothing is
   deleted in a move.
   Check: session-master-kit/plugins/project_checks.py (settings `loose_files` for new files, `links` for moved documents).
28. KEYWORDS LINE IN EVERY DOCUMENT OF docs/: `Keywords: a, b, c` directly under the title of a `.md` file (after front matter), in the
   first or second line of a `.txt` file. 5 to 10 terms a reader would type that the title does not say: other names, tool and command
   names, error texts, abbreviations; no filler, no sentences. Every new document; an existing one when it is changed.
   Check: `python3 -I session-master-kit/doc-search.py keywords --check`.
29. Every rule is enforced by a tool, a test or a script, if possible: a refusal before the action (naming the rule and the right way),
   else a hook, else a test, each tried with a planted breach. A rule names its check by path or exact command (`Check: PATH or COMMAND`)
   or `Check: none, WHY`. Check: session-master-kit/plugins/project_checks.py (setting `rule_checks`: claim and status name the rules
   without one).
30. EVERY TEXT OUTPUT IS COMPRESSED BY DEFAULT: logs, reports, traces, tables, JSON and other text which a program, a test or an agent writes
   is stored compressed as soon as it is closed, by the file system where it can (macOS: `ditto --hfsCompression`, the file reads as
   before) or with gzip. A new tool that writes text does this itself. Left plain: a file still being written to, files kept in git,
   databases, and files of up to 4 KB, where nothing is saved. Check: none, the kit does not compress a job's output yet.

## This project's rules
<!-- Fill in your project's rules, for things that are expensive or impossible to undo and things agents got wrong before.
     Give each a `Check:` line like those above. -->
31. <e.g. Generated images: only the generator's pixels; locally only stitch, scale, crop, encode. No hand fixes. Check: none, WHY>
32. <e.g. Never change public API names, serialized class names or database migrations without asking. Check: PATH or COMMAND>
33. <e.g. Never delete results which cannot be made again. Check: PATH or COMMAND>
34. <e.g. Builds and long test runs only on the test machines. Check: none, WHY>
