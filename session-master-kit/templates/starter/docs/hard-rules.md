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
9. Rules, pitfalls and settings go into the matching file below `docs/` when they are learned. Search with `doc-search.py` and
   `code-search.py` before reading large files.
10. Every document below `docs/` (`.md`, `.txt`) has a line `Keywords: a, b, c` directly under its title (`.txt`: first or second
    line): 5 to 10 terms a reader would type that the title does not say. New documents always, older ones when changed.
