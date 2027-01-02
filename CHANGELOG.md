# Changelog

## 15.20.0 - 2027-01-02

- To stop the kit in an emergency, run `sh session-master-kit/emergency.sh stop` from the project folder. On Windows, use `session-master-kit\emergency.cmd stop` in Command Prompt.
- The stop holds waiting jobs and attempts to stop active agents, queue jobs and services for this installation. Its report flags anything it could not confirm and lists open coding sessions to close by hand. On Windows, the list can miss some sessions.
- Run the same script with `check` to verify the stop and check the task and question records and installation while services are down.
- Run the script with `resume` after a successful check to bring services back in stages. Waiting jobs stay on hold so you can review them before releasing them.
- Results from queue jobs that finished before cancellation are kept, and the queue collects their outputs after services return.
- Ask your coding agent to use `handover-session-master-emergency` to take over during a stop. The handover reports what happened and waits for you before starting work.
- From the project folder, stop an individual service with `python3 -I session-master-kit/master.py services stop NAME`. On Windows, replace `python3` with `py -3`, or use `python` if `py` is unavailable. The service stays off until you run the same command with `start` in place of `stop`.

## 15.19.0 - 2027-01-02

- Run Copilot CLI agents now or put them in the queue. Enable Copilot in **Providers**, turn off **Master provider only**, and pass `--provider copilot` to `master.py agent-run` or `master.py queue agent`.
- Let Copilot review changes automatically by turning on **Use for reviews** under **Model Limits**. To pick up a Copilot job where it left off, keep its work folder and run `master.py agent-run --follow-up JOB BRIEF`.
- Set up Copilot CLI 1.0.52 or later on Windows from Command Prompt with `py -3 -I session-master-kit/installer.py setup "PROJECT" --provider copilot`. You can run setup from the extracted source ZIP without Git or administrator rights.
- Manage commits to more than one Git repository per project. Add each extra repository under `repos` in the project settings, give it its own Git permissions and select it with `master.py git-commit --repo NAME`.
- See how much disk space your repositories use in **Projects**. With the optional GitHub CLI (`gh`), the kit flags archived GitHub repositories and blocks commits to them.
- Search Copilot CLI prompts, replies and failed commands with `log-search.py`. The same project and topic filters work for Copilot logs.
- Copilot now gets kit notices at the start of a session and, in the main session, at the end of a turn. The kit saves handover notes before Copilot trims the conversation.
- If installation checks run out of time, the kit keeps the installed files and lists the unfinished checks. Rerun them from the project folder with `python3 -I session-master-kit/master.py kit-check --self-test` (Windows: use `py -3`).

## 15.18.0 - 2027-01-01

- See where your tokens go in **Token Usage**. Use **Work** to filter by coding tasks, reviews, research or other work, and see each category’s share for the selected period and provider.
- Pin a queued job to specific machines with `--only`, even without `--why-only`. Use `--prefer` if the job may run elsewhere.
- Background jobs stopped to free memory keep the time they’ve already waited. After three such stops, the job gets a machine to itself and the main session is notified if low memory stops it again.
- Hide individual warnings with **Ignore** in **Context window**. Bring them back with **Show again** under **Panel options** → **Ignored warnings**.
- On Windows NTFS and Linux Btrfs, **Context window** warns when new files in agent work folders lack compression. Where available, **Apply** previews the change and lets you enable compression for new files.
- If the scheduler stops just after adding a recurring task, it can now find that task on restart even if you’ve already completed it.
- With meaning-based log search enabled, `log-search.py stats` shows how many words are ready for that kind of search.
- Code and document indexing now tell you when another run is already using the index.

## 15.17.0 - 2027-01-01

- Recurring tasks accept a crontab line. The Task Loop panel explains it in words, shows the next three runs and lists the scheduled tasks of the day.
- `q-said` records an answer you typed in chat, when your whole message is the number of the question and the answer, such as `Q12: b`.
- **Ask for progress?** sends `Progress?` into a question with one click.
- The dashboard saves answers and follow-ups faster. **Search questions** and **Search logs** stand side by side, and **Merge with...** explains why a question cannot be merged.
- The dashboard names editors that do not skip the `.smk` folders. A button asks the master to set them up.
- The compaction hint comes later, at 93 % of the limit, and asks to save lasting notes in the documents first.
- On macOS the kit compresses old text files in the work folders of ended agent jobs once a day. They read as before. `"compression": {"enabled": false}` switches it off.
- Agents that ended more than three days ago leave the overview unless something still waits for them. `status-all --full` shows them.
- A recurring task no longer runs twice when the kit stops right after adding it.
- Leaving the search of **Merge with...** returns the keyboard focus to its button, and **Show earlier messages** keeps your place.
- `git-commit` can push a repository with light history over https.
- The setting `question_trigger_words` lists words of your own. A question text which holds one is not written before you confirm it: in the dashboard, or with `--allow-trigger`.

## 15.16.0 - 2026-12-31

- Search task results, blocked work and question threads together. Open the matching task or question directly.
- The Questions panel puts requests waiting for the master first. The browser tab counts unread open questions.
- The dashboard confirms a reply as soon as the kit saves it and notifies the master.
- Joint reviews now group up to four changes by default.

## 15.15.1 - 2026-12-30

Older agent runs, tasks and questions can be edited again. When a timestamp lacks a time zone, the kit keeps the recorded time and adds the machine’s local offset.

## 15.15.0 - 2026-12-30

### Breaking changes

- Stop older kit processes on every machine before upgrading. New writes use ledger format 3. Going back requires a pre-upgrade backup and loses later entries.

### Changes

- The kit reads older records in place and refuses unsupported schema versions.
- One-click answers keep their exact wording and the question they belong to.
- You can edit a task in the dashboard and then change it from the command line without breaking the task view.

## 15.14.1 - 2026-12-30

Briefs now allow up to 10 seconds to find earlier decisions in a large ledger before continuing without them.

## 15.14.0 - 2026-12-30

- Search past decisions by topic with `log-search.py decided TOPIC`.
- With log search configured, a brief can include up to eight relevant instructions from earlier tasks.
- Search tries related words only when the full query has no exact match.

## 15.13.0 - 2026-12-30

- Closing a job keeps its work folder. Use `archive JOB` to save results and remove the folder.
- Joint reviews distinguish critical, major and minor faults. Minor faults stay visible for later work.
- The queue explains why it skipped a preferred machine.
- The token chart refreshes when usage shifts between hours even if the total stays the same.

## 15.12.0 - 2026-12-29

- Search session logs across Claude Code, Codex and Antigravity.
- Trace a function’s callers across several levels, or follow the calls it makes.
- Choose which providers can review changes. The dashboard warns when no reviewer has quota left.
- New installations give agents read-only Git access by default.
- Queued jobs can wait on a decision. An earlier answer cannot satisfy a later request for approval.
- Restart services and the dashboard after upgrading. Start a new Claude Code session to load the compaction changes.

## 15.11.0 - 2026-12-28

- Patch checks catch changes to the starting copy and patches that fail to reproduce the submitted files.
- Use `.smk-ignore` to exclude files and folders from searches.
- Jobs waiting on a merged question now follow the surviving thread.
- The dashboard keeps one token chart. Check integrations that used removed panels or their data fields before upgrading.

## 15.10.0 - 2026-12-28

- Drain the queue before upgrading. Restart services afterward and run `master.py next reset` once.
- New jobs use project work folders under `.smk/agents/` by default.
- Merge related questions or split a thread from the dashboard.
- A review that runs out of context cannot pass.
- Mark queued tests with `--background` or explain why they need the main queue with `--why-main TEXT`.

## 15.9.1 - 2026-12-28

A busy ledger now reports when a write saved nothing, even on the first entry. You can retry that request without creating a duplicate.

## 15.9.0 - 2026-12-28

- Choose different launch modes for short and long jobs. Regenerate pending continuation briefs after upgrading.

## 15.8.0 - 2026-12-27

- The queue plans waiting jobs across all machines. Drain it before upgrading or reverting.

## 15.7.0 - 2026-12-26

- The queue uses past runs to estimate how much time and memory a job needs.

## 15.6.0 - 2026-12-26

- Agent jobs can wait in the queue until their prerequisites are met.

## 15.5.1 - 2026-12-26

### Upgrade notes

- Sessions with separate state folders now see the same queue. Restart the queue service and dashboard after upgrading.

## 15.5.0 - 2026-12-26

- A shared queue distributes commands across machines. Antigravity replaces the previous Gemini command line.

## 15.4.0 - 2026-12-25

### Upgrade notes

- Tasks can inherit topics from linked questions. Before reverting, remove the Antigravity stop hook if you use sub-agents. The older hook treats a worker exit as a master exit.

## 15.3.0 - 2026-12-24

- A guard restarts the local server after a crash.

## 15.2.0 - 2026-12-23

- A configurable disk space limit can stop new agents and large writes.

## 15.1.0 - 2026-12-22

- Projects keep temporary work under `.smk/tmp/`.

## 15.0.0 - 2026-12-22

### Upgrade notes

- Install Python 3.12 or later before upgrading. The local server serializes writes and SQLite indexes the ledger.

## 14.2.0 - 2026-12-21

### Upgrade notes

- Claude Code can run foreground jobs. Review Claude context limits and scripts that parse task loop messages.

## 14.1.0 - 2026-12-20

- The dashboard can rebuild search embeddings and suggest documents to consolidate.

## 14.0.0 - 2026-12-20

### Breaking changes

- Save edits to the enabled `task_progress.py` before the installer overwrites it. Plugin callbacks for `loop_tick` require a positive integer `interval_seconds`.

## 13.2.2 - 2026-12-20

- The dashboard skips unrelated messages when reading large Codex histories.

## 13.2.1 - 2026-12-20

- The SQLite panel can ask the master to set up local semantic search.

## 13.2.0 - 2026-12-20

- Local embeddings let question search match paraphrases and add semantic matches to document search.

## 13.1.0 - 2026-12-20

- The Ledger panel shows revision counts, snapshot activity and time spent waiting for locks.

## 13.0.1 - 2026-12-20

- The switch for exporting decisions now waits for a busy writer.

## 13.0.0 - 2026-12-19

### Breaking changes and migration

- Stop the dashboard and task loop before upgrading. Back up the ledger first. The installer converts it to revisions that older kits cannot read. Restart both services with the new kit.

## 12.6.2 - 2026-12-19

- The Questions panel keeps answered items above topic groups after you read them.

## 12.6.1 - 2026-12-19

- The Answered button stays visible after you read a reply.

## 12.6.0 - 2026-12-19

- Claiming the master role installs hooks for the incoming provider and refreshes existing hooks.

## 12.5.0 - 2026-12-19

- A three-way merge combines reviewed patches in a clean working copy.

## 12.4.0 - 2026-12-18

- Kimi Code joins the supported agents. Code, test and full-rules briefs now require a `STOP AFTER:` line by default.

## 12.3.0 - 2026-12-18

- Schedule workers across devices and read upgrade notes generated for your installed version.

## 12.2.0 - 2026-12-18

- Replies return the conversation to the front of the unread list.

## 12.1.0 - 2026-12-18

- Maintenance closes inactive jobs and protects work awaiting handover.

## 12.0.0 - 2026-12-18

### Upgrading from 11.9

- The new Python package keeps existing script and hook paths. Check older plugins with `master.py plugins --check`.

## 11.9.0 - 2026-12-17

- Schedule recurring reviews of open questions.

## 11.8.0 - 2026-12-17

- Finished jobs retain reports, briefs and patches after removal of their work folders.

## 11.7.0 - 2026-12-16

- The first master claim can infer a missing project name.

## 11.6.0 - 2026-12-16

- Attach pictures to an open question without starting another thread.

## 11.5.0 - 2026-12-16

- Tasks can wait for answers, other tasks or a minimum kit version.

## 11.4.0 - 2026-12-16

- Start a conversation from the dashboard or command line and reopen it with its history intact.

## 11.3.2 - 2026-12-16

- Dashboard lists refresh after command-line edits even when a cached snapshot is available.

## 11.3.1 - 2026-12-16

- Windows checks now tolerate differences in line endings.

## 11.3.0 - 2026-12-16

- Devin Local gains project hooks through the Windsurf adapter.

## 11.2.1 - 2026-12-15

- Updated the default Codex models for each work tier.

## 11.2.0 - 2026-12-15

- Claude Code hooks now run at session start.

## 11.1.0 - 2026-12-15

- Projects can coordinate heavy jobs and see which master sessions share the machine.

## 11.0.0 - 2026-12-15

- The redesigned dashboard groups work into panels with adjustable heights.

## 10.10.0 - 2026-12-14

- A guard reminds the master to prepare for context compaction.

## 10.9.0 - 2026-12-14

- Pause tasks without closing them and resume them later.

## 10.8.1 - 2026-12-14

- Dashboard dialogs keep keyboard focus and stay open when you click outside.

## 10.8.0 - 2026-12-14

- The task loop prompts the master to start pending work and check stalled jobs.

## 10.7.1 - 2026-12-14

- The packaged command can set up a project and includes dashboard assets.

## 10.7.0 - 2026-12-13

- The installer creates handover instructions for additional coding agents.

## 10.5.1 - 2026-12-11

- Optional macOS checks no longer hold up a release.

## 10.5.0 - 2026-12-10

- An optional hook suggests indexed search when an agent repeatedly reads an unchanged file.

## 10.4.0 - 2026-12-10

- Codex and Antigravity join Claude Code as supported hosts.

## 10.3.1 - 2026-12-10

- Release jobs run in sequence to prevent conflicts between successive pushes.

## 10.3.0 - 2026-12-10

- Usage reports compare daily, weekly and monthly totals with the previous period.

## 10.2.0 - 2026-12-10

- Track tokens, time and model usage by task.

## 10.1.0 - 2026-12-10

- Plugins can respond to prompts, tool calls and session events.

## 10.0.0 - 2026-12-10

- Each project gets a single kit folder. Scripts locate the project from their installed path.

## 9.10.2 - 2026-12-10

- The plugin guide covers development, installation and event handling.

## 9.10.1 - 2026-12-10

- Ledger imports preserve multiline entries when regenerating Markdown lists.

## 9.10.0 - 2026-12-10

- Python plugins can register commands and react to project events.

## 9.9.0 - 2026-12-10

- An append-only JSONL ledger records task and question history.

## 9.8.0 - 2026-12-09

- A feedback ledger tracks issues through review and resolution.

## 9.7.2 - 2026-12-09

- The release workflow publishes a versioned archive after checks pass.

## 9.7.1 - 2026-12-09

- A failed optional macOS check raises a warning.

## 9.7.0 - 2026-12-08

- Session startup reports large handover notes and estimates their token cost.

## 9.6.0 - 2026-12-08

- Questions can include a default answer.

## 9.5.0 - 2026-12-08

- Working trees share the project’s code and documentation indexes.

## 9.4.0 - 2026-12-08

- The kit writes briefs to disk and checks for unfilled placeholders.

## 9.3.0 - 2026-12-07

- Preparing a brief registers the agent and warns about heavy machine load.

## 9.2.0 - 2026-12-07

- Code search indexes definitions, callers and references in SQLite.

## 9.1.1 - 2026-12-07

- The README adds a comparison of token use before and after changes.

## 9.1.0 - 2026-12-07

- Session statistics track token use. Document search returns matching sections.

## 9.0.0

- The kit runs on macOS, Linux and Windows.

## 8.0.0

- The master can record, list and close tasks.

## 7.0.0

- Agent status files tell the master when a job finishes or fails.

## 6.0.0

- The master can keep the machine awake during long jobs.

## 5.0.0

- A shared question list tracks requests that still need an answer.

## 4.0.0

- Agents receive related messages together. Stop and cancel requests go through immediately.

## 3.0.0

- Each job has one owner and a short report. The kit tracks usage by model.

## 2.0.0

- Project rules and a brief template define what agents must read and check.

## 1.0.0

- A master lock, shared inbox and process registry coordinate coding sessions.
