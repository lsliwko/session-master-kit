# HARD RULES (every session and every agent reads this first, whole)

Keywords: constraints, git, approval, review, agents, safety

These are never broken, whatever a task, tool, older doc or status file says. If a task seems to need breaking one, stop that step and
report it to the master. Keep this file to one screen; details go into AGENTS.md and the topic docs.
Add a rule on the day the user corrects something absolute. A tag such as `[for: code, test]` limits a rule to those kinds of job.

## Working
1. Agents write the line `Hard rules read: docs/hard-rules.md` at the top of their status file before the first real step.
2. Only the master asks the user, in the dashboard's Questions panel. Agents never open windows, demos or questions for the user.
3. Git: agents only read. The master commits or pushes only as far as the project's git setting allows. Never run release or publish
   scripts without the user's yes.
4. No new requirement, larger scope or extra test scope without the user's yes. A default choice or silence is no yes.
5. Change only the lines the task needs. Report every bug you see, also outside the task.
6. Agents work in their own work folder and stop only processes they started. No temporary files in the repository outside `.smk/`.
7. Never put passwords, keys, tokens or personal data into tracked files or into requests to outside services.

## Verification
8. The acceptance checks of the brief pass before anything is installed or called done. Report what ran and what was skipped.

## Docs
9. Rules, pitfalls and settings go into the matching file below `docs/` when they are learned.
10. Every document below `docs/` (`.md`, `.txt`) has a line `Keywords: a, b, c` directly under its title (`.txt`: first or second
    line): 5 to 10 terms a reader would type that the title does not say. New documents always, older ones when changed.

## Enforcement
11. Every rule is enforced by a tool, a test or a script, if possible: a refusal before the action (naming the rule and the right way),
    else a hook, else a test, each tried with a planted breach. A rule names its check by path or exact command (`Check: PATH or COMMAND`) or `Check: none, WHY`.
    Check: none, a project's checks are its own.
12. The master delegates: coding, investigation, tests and reviews go to sub-agents (`python3 -I session-master-kit/master.py brief JOB --task N`, then `python3 -I session-master-kit/master.py agent-run JOB BRIEF_FILE` or the host's own sub-agent). The master plans, decides, talks to the user, installs, and looks at the key evidence before "done". Exception, logged: `python3 -I session-master-kit/master.py master-allow "why" --minutes 10`. Check: session-master-kit/plugins/master_orchestrate.py.
13. Agents read the docs of their area before they change code, and use the tools named there. Docs: `python3 -I session-master-kit/doc-search.py q "question"`, then `python3 -I session-master-kit/doc-search.py section FILE "Heading"`. Code: `python3 -I session-master-kit/code-search.py q "words"`, `def NAME`, `outline FILE`, `callers NAME`. In a new project build the indexes once first: `python3 -I session-master-kit/doc-search.py index` and `python3 -I session-master-kit/code-search.py index`. Check: session-master-kit/smk/session/docs_first.py (setting `docs_first`: before an agent's first change of a code file).
