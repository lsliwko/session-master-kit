# HARD RULES (every session and every agent reads this first, whole)

These are never broken, whatever a task, tool, older doc or status file says. If a task seems to need breaking one: STOP that step and
report it to the master instead. Keep this list SHORT (one screen); details live in AGENTS.md / topic docs.
Agents: write the line `Hard rules read: docs/hard-rules.md` at the top of your status file before your first real step.

<!-- Fill in your project's rules. Examples of the kind that belong here: things that are expensive or impossible to undo, and things
     agents got wrong before. Add a rule the same day the user corrects an agent on something absolute. -->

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
12. When master_notes is installed, sub-agents submit user-question requests via master.py q-request; only the master promotes them.
    Record bug fixes in the improvement ledger. When idle, the master runs `master.py improvements queue` and executes the linked tasks.
13. Report in the brief template's 6-line format (DONE/CHECKS/JUDGEMENT CALLS/RULES/QUESTIONS/COST); numbers before pictures;
    details in your status file `docs/agent-status/<job>.md`. Stop means stop everything (no leftover processes).
14. Every code change needs concise in-code documentation at the changed logic (comments/docstrings) explaining what it does and why, so another model can understand it from source. Update matching docs when behavior changes; commit messages and status reports do not replace source documentation.
15. The master delegates implementation and coding to sub-agents when feasible, and focuses on orchestration, review, and communication. The master may perform reviews and small coordination fixes directly.
