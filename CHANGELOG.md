# Changelog

All notable changes to Session Master Kit. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow `MAJOR.MINOR.PATCH` (`VERSION` file, `master.py version`).

- **MAJOR:** breaking change (state formats, removed or changed commands, hook configuration).
- **MINOR:** new features, commands or hooks that keep old state files and hook entries working.
- **PATCH:** fixes and docs only.

Versions 1.0.0 to 9.0.0 are the numbers given retroactively to the releases before the `VERSION` file existed (9.1.0); they have no date.

## 15.16.0 - 2026-12-31

### Added

- Setting `guard_whitelist`: shell commands the user allows the claimed master although a check of the kit refuses them, as regular expressions for the whole command. It never counts for agents and never opens the master lock.
- **Search logs** in the Questions panel searches what was said in questions and tasks, as the ledger holds it now, with the reasons of `t-block`, status texts and task results, and opens the question or task of a message. A note that only the progress or the release record of a task holds is not found. Excluded projects and topics stay out.
- `log-search.py decided` shows the time to the second and names a later answer of the same question. Briefs show the same lines.

### Changed

- The **Questions** panel lists the questions waiting for the master above the read ones.
- `master.py git-commit` stages in a copy of the index: a run that fails or is killed before the commit leaves the index as it was, and a change that another program stages meanwhile is no longer taken back. With the Git setting `light.history` set to `true` it works in a clone without old file contents and downloads none of them (Git 2.45.1 or later).
- A joint review holds at most 4 changes, and a waiting batch starts early at 4 (both were 8). `batch.review_group` sets another size of a review.
- The browser tab shows the number of unread open questions, without blocked tasks.
- A question row shows its last change with date and time; an edited text, a note, a script result and asking again count too.
- An answer, reply or new question sent in the dashboard is confirmed once it is saved and the master is notified; the lists are written afterwards. The **Questions** panel no longer waits for the tasks and statistics.
- The dashboard and the queue repeat less work: unchanged token statistics are not read again, nor a process registry above 4 MB, and between two full scans the disk use measures mostly changed files only.

### Fixed

- A follow-up in a merged question stays "Waiting for master" until the master writes in the question it went into. The result of a finished task does not count.
- **Add question** shows "Waiting for master" only while the message is being sent.
- A model assessment for task number 0 is refused.
- The task loop writes its reminders to the inbox as plain text.

### Tests

- Time limits of tests are five times as long: they stop a hanging test, not one on a slow machine.
- The browser check of the dashboard runs again; its test data had a field that ledger format 3 does not know.

## 15.15.1 - 2026-12-30

### Fixed

- Agent runs, tasks and questions written by older versions can be changed again: 15.15.0 refused records whose times had no time zone. The old time is kept and gets the offset of this machine.

## 15.15.0 - 2026-12-30

### Added

- Every new ledger entry, task text and local record (mail, jobs, reminders) carries its schema version. Older entries are read in place; an unsupported version is refused.
- One-click answers are stored as structured choices with their exact text and stay bound to the question they answer. Picture approvals and script results are shared by the dashboard and the command line.
- Starter hard rule 30: text output is stored compressed by default. The examples for a project's own rules now start at 31.

### Changed

- New ledger entries use format 3. Close every older kit program on every machine before the update: an older one can still append entries of format 2. Going back needs the backup made before the update and loses later entries.
- The loose modules and the provider adapters now live in the packages of `smk`, with normal imports. The old file names stay as thin starters; commands and hook entries are unchanged.
- One module does all safe writing, JSON reading and file locking of state files.

### Fixed

- The Questions panel shows "Waiting for master" from the moment a message is sent until the master replied or handled it. Waiting questions are no longer cut off by the row limit.
- The task view no longer fails with an error after a task was edited in the dashboard and then changed on the command line.
- `benchmark/live_ab.py` checks the value of `TAX_RATE` instead of its text, so a comment behind it no longer fails a correct answer (#2).

## 15.14.1 - 2026-12-30

### Fixed

- `master.py brief` now allows 10 seconds for the earlier orders search so that larger ledgers can return matches before the timeout.

## 15.14.0 - 2026-12-30

### Added

- `log-search.py decided "TOPIC"` lists the user's orders and answers with the chosen option, newest first.
- `master.py brief JOB --task N` adds up to eight earlier orders of the user on the same topic when `log_search` is configured. Set `log_search.in_briefs` to `false` to switch it off.

### Changed

- Log search tries related words only when the whole query has no exact hit.

## 15.13.0 - 2026-12-30

### Changed

- Removed `sweep-work` and the `work_sweep` settings. Existing settings are ignored. `agent-done` keeps the work folder. Use `archive` to save results and remove it.
- At the end of `agent-done`, the kit rechecks temporary folders and unchanged copies in `.smk/waiting/`. They must have waited at least 24 hours before deletion.
- Joint reviews grade faults as critical, major or minor. Only critical and major faults require repair before a pass. Ungraded faults count as major. The batch list and dashboard show minor faults for later.
- The default pack combines six source and fixture checks and removes 34 minor tests. Agent briefs require user approval to expand test scope, limit planted faults to code that can lose data and exclude tests for minor faults.

### Fixed

- `agent-done` checks the report named in the brief even when the default report is empty.
- The documentation check matches completed searches to the job and counts each search only once across native agents.
- The queue lists earlier machines skipped when a preferred machine is unavailable.
- The queue ignores malformed job records when choosing a background job to stop.
- `release-review` rejects incomplete or repeated project options.
- `release-review` rejects empty versions and versions outside a batch’s release tags.
- The question check counts the choices shown on answer buttons.
- The hourly token chart refreshes when a stats row changes even if the total stays the same.
- The pre-tool hook checks working folders for invalid text before resolving paths.
- The pre-tool and Codex patch hooks refuse invalid UTF-8 with exit code 2 and a readable error.
- The dashboard action scenario supplies two choices.
- The gate, project list and script integration checks have individual time limits.
- The SQLite panel no longer calls the machine metrics database of the queue service or the query databases leftovers.

## 15.12.0 - 2026-12-29

Upgrade: install, restart the services and the dashboard, reload open pages, start a new Claude Code session so that it loads the new mod. No state format changes and no file is rewritten, only the code search index is built again once; new fields are optional; records of 15.11.0 are read. The automatic clean-up of finished agents' folders is now off by default: to keep it, set `"work_sweep": {"enabled": true}` in `session-master-config.json` (a value already written there is kept; `sweep-work` by hand works as before). A script attached as a button needs the execute bit (not on Windows). A reply into a question with buttons needs `--ask` or `--clear-buttons`. With `reviews.prefer_codex: true` only gpt is ticked for reviews, and a review no longer falls back to another provider when Codex has no allowance: it waits (enable gpt in the Providers settings).

### Added

- SQLite panel: **Ask master to resolve leftovers** appears when a database is marked leftover. It posts the paths and sizes to the master inbox, once until the post is handled; the dashboard deletes nothing.
- Token usage panel: switch **Master session only**. Chart, totals and hour table then count the master sessions only (no agents), for every provider; the panel says how many runs could not be told apart and were counted as agent.
- Job queue: a held place (`QUEUE_HOLD=1`) is no longer ended when its machine is short of memory, and does not protect older background jobs from being ended: its work runs outside the queue, so ending the place freed no memory.
- `cache_gb` for a queue machine: the size of its file cache (default a quarter of the disk of `work`); it is pruned before every start and when the disk is short, the least recently used files first.
- `queue works ID MACHINE/NAME` for work on another machine.
- `code-search.py tree NAME`: the callers of a method, or with `--down` the methods it calls, over several levels in few lines.
- `code-search.py callers Owner.name`: the calls of that class first, uncertain ones and those of other classes in groups below.
- `log-search.py`: search of the session logs of Claude Code, Codex and Antigravity, of agent reports and ledger answers (`said`, `failed`, `job`, `show`, `words`, `lists`, `index`), with related words; excluded projects and topics (settings `log_search`) are left out when a log is read; after a change of the setting, or when a task moves to another project later, a rebuild of the index (delete `logs.sqlite` and run `index`) removes what was stored before. With an unreadable configuration file or a setting of a wrong type nothing is indexed or shown.
- "Use for reviews" per provider in Model Limits: reviews run only on ticked providers. It replaces `reviews.prefer_codex`.
- The Context window panel warns when no reviewer has allowance left, with the waiting reviews and the reset times.
- A job whose name sounds like a review and is of another kind gets a warning.
- Attached script buttons are read back and checked; a script without the execute bit is refused.
- **Open again** beside the dashboard's note about inactive script buttons.
- Joint reviews at fixed times: with `batch.review` on, waiting changes start at the next full hour (setting `batch.review_every_minutes`), earlier at 8 changes, 300 KB or urgent; finished coding jobs go on the list by themselves.
- `batch add ... --release X.Y.Z` starts the changes before a release at once.
- A review outside the batch list needs a brief line with its reason.
- The daily check shows individual and joint reviews and the joint share per week; each review run records its number of changes.
- `templates/review-strict.md`: stricter rules for reviewers.
- `queue hold ID` and `queue release ID` also work for a waiting command job. A held job starts nothing and keeps no room; released, it has its old place again.
- Safety-net compaction (Claude Code, on by default): the master session compacts itself after 50 quiet minutes, while its one-hour prompt cache still holds the conversation, from 150,000 tokens of context. No prompt follows. Settings below "Self-compaction" in the Context window panel: `safety_net_compaction`, `safety_net_compaction_minutes` (5 to 55), `safety_net_compaction_tokens` (from 100,000, or the hard limit when that is lower). The compaction history counts its own kind, `safety-net`.
- `master.py self-compaction --safety-net --session ID`.
- The provider row badge, now "New recommendations", also appears for a new recommended prompt cache lifetime; `new_lifetimes` in the providers panel.
- The Limits dialog says when the recommendations were computed, how often and from how many days, and shows the measured reason of each recommended cache lifetime.
- The master's task loop computes the recommendations too (with `context_tuning.enabled`), so a day without a prompt is not left out.
- "Safety-net compaction" says how many minutes before the cache ends it runs.
- `master.py finish JOB --patch FILE [--result TEXT]`: after the install of a finished job's patch, the project's steps, `agent-done` and, with `--result`, `t-done` in one command (INSTRUCTIONS.md "Finish a job"; macOS and Linux). A run that was cut off is never repeated by itself.
- Setting `finish_steps` (home and `projects.KEY`): the commands `finish` runs, each with a name and optionally a time limit. A sub-agent cannot change it.
- `t-done --run-id ID`: closes the tasks only when this agent run ended as DONE, was not replaced and has exactly these tasks, checked under the ledger lock.
- `--no-answer-needed` for `q-add`, `q-reply`, `q-reopen` and `q-write`: a confirmation or status update, shown as **For information**; it does not wait for the user. New optional ledger field `no_answer`, new `info` field in the dashboard API.
- Trial, off by default: with `index_watch.change_reports` the index watcher leaves out a project below whose folder the system reported no change (inotify, FSEvents); every project is still indexed every `index_watch.full_seconds` (60).

- Plugin `project_checks` with one setting per check: protected places, release gate (with the new command `release-review`), broken links, loose files, large files, line ends, headless browsers, rules without a `Check:` line, no install while a demo is open (PLUGINS.md 4.4.2). Off in an existing project; a new install switches on links, loose files, large files, line ends, the rule report and the demo check.
- `templates/smk-self-compact/README.md`: how each provider compacts itself; Gemini CLI and Antigravity cannot.

### Changed

- One rules list, `templates/starter/docs/hard-rules.md`, numbered from 1 without gaps, the four blanks of a project at the end; `templates/hard-rules.md` is gone. New rules: protected places, no release without a yes, tests fail first and stay small. A project's own rules file keeps its numbers and is not touched.
- `templates/compact-on-request` moved to `templates/smk-self-compact/compact-on-request`.
- A new install switches `git_guard` on: agents only read Git.

  Old numbers of the two lists (`long` = `templates/hard-rules.md`, `starter` = the list of a new project) and the new one:

  | long | starter | new | | long | starter | new |
  |---|---|---|---|---|---|---|
  | | 1 | 1 | | 20 | 5 | 15 |
  | 5 | 2 | 2 | | 8 | 6 | 16 |
  | 12 | | 3 | | 25 | 13 | 17 |
  | | 4 | 4 | | 26 | 14 | 18 |
  | | 3 | 5 | | 3 | 8 | 19 |
  | | 7 | 6 | | 4 | | 20 |
  | | | 7 | | | | 21 |
  | | | 8 | | 13 | | 22 |
  | 17 | | 9 | | 27 | | 23 |
  | 15 | 12 | 10 | | 9 | | 24 |
  | 11 | | 11 | | 10 | 9 | 25 |
  | 18 | | 12 | | 14 | | 26 |
  | 19 | | 13 | | 22 | | 27 |
  | 21 | | 14 | | 23 | 10 | 28 |
  | | | | | 24 | 11 | 29 |

  The blanks 1, 2, 6 and 7 of the long list are now 30 to 33.

- Less repeated disk work in the services: the size of a job's work folder is read with one listing per folder, the usage chart asks the working folder once for all recorded rows, and an indexing round resolves each folder's real path from its parent's and looks at a document only after the exclusions.
- Less work where nothing needs it: the queue counts used tokens only for a provider with its own budget, the dashboard opens an unchanged transcript and builds the two usage windows without agent runs, rewritten statistics parse the changed lines only, joins search removed names only for the report that lists them, task waits replay questions only for a wait on a question, and `refs` with several names reads each file once.
- `refs` and `uses` read only the files that can contain the name; the answers are the same. The index has schema 4.
- The first search in a copy of one project folder takes over only the lines of its files.
- The hint after a broad grep names the ready command (`def`, `callers`, `tree`, `refs`) and reads the values of grep and rg options.
- `index-use` counts no `sed -n` with line numbers as a grep, and `tree` as a search.
- Question and task texts which hold an option of their command are refused; backticks let the word through.
- A master text which speaks of a button on a question without working ones is refused (`--no-button-check "WHY"` overrides and is recorded).
- A write which would leave a question with script buttons answered or closed is refused (`--ask` or `--clear-buttons`); question writes say which buttons the question has; `q-reopen` takes `--` before its text.
- Handoffs: the note names the files and lines the successor must read, the decisions taken and the next command; the continue brief says to read only these first. An agent with under about 30k tokens of work left finishes instead of handing over, and none hands over before its limit.
- The drift panel names each reason in words and counts them.
- `agent-done` and `outside --apply` delete no folder at once: a closed job's temporary folder and copy wait in `.smk/waiting/` of its project and are deleted by the regular clean-up after 24 hours at the earliest, after the same checks.
- A job closed with `--result bad|partial`, or whose status says `FAILED` or `BLOCKED`, joins nothing to the next version.
- The hook scripts may use `curl`, always with the Python client as fallback; no other kit code or test starts it.
- A batch review records no zero or repeated counts, asks a file or test for a dismissed miss, and `batch passed` needs the verdict of a review job which is not a coder of the batch.
- A sub-agent is told apart from the master for every host that sends a child id; the older shell tool name has its matcher in the Antigravity and Codex templates.
- A start condition on an approval question holds only after an approval.
- With `in_order`, a heavy job takes the first machine of the list that can take it; the skipped machines are recorded.
- `agent-done` asks the reading line first with its path, text below a requested heading and the named report file.
- `docs_first` counts a search only after it has completed, and none of another agent job (new field `agent` in `sqlite-metrics.jsonl`).
- `agent-done --run-id` accepts the run id of every registered agent, not only of external runs.
- The queue sends a folder only when it fits on the machine's disk, cleans a short disk of the least recently used cached files and reports it once; `--only` which names last-resort machines alone always binds.
- A text for the user to answer with exactly one real one-click answer is refused; a free-text choice does not count, nor does a letter in brackets directly behind a word, as in `file(s)`, which gets no button either. No task can newly wait for a question for information.
- `agent_kind_efforts`: an effort may follow the weekly allowance, `{"effort": "xhigh", "below": 30, "then": "high"}`; the start line names value and reason.
- Less repeated work: the registry of running agents and the disk panel are parsed once per change of their file, Antigravity transcripts are listed once per request, a section of a document is looked up in the matching files only, statistics rows are read line by line, `agent-mail` loads no listener.
- Less repeated work: answers of a question, owners of ledger entries, linked and started tasks, token totals after a charge, status folders, times of the registry, write places, waiting jobs of a shared queue.
- The ledger lock is held for a shorter time: the checks of a status, completion, answer or dependency no longer draw the lists, the charge of an agent run and the questions of an answer are worked out before the lock, an agent's end that owns no progress reads no task titles, and the lasting facts are written at most 10 at a time.
- Windows: a process waits for a busy lock in the system instead of asking again and again. Network drives are still polled.
- Less repeated work in queue planning, the queue charts, waiting agent jobs, status file lookup, the leftover-process watchdog and multi-task briefs.
- macOS: the start time and the state of one process come from the kernel instead of a `ps` for each question; `ps` still gives the process table, command lines and the processes of other users.
- macOS: the queue reads the memory level from the kernel instead of starting `sysctl`.
- `proc-wait`, the watch over a taken-over dashboard server and the queued command after a demo react when the process ends (kqueue, pidfd, a wait on the process handle) instead of at their next look; their other checks keep their times.
- The dashboard asks the file system once per request about each transcript, for all projects, the quota check and the token chart together.

### Fixed

- `feedback-ledger.py verify`: a `FAIL` line which fits two items (one name is the start of the other) fails both, so no failure is cleared by the text behind a name.
- One-click answers: an option of which the button would show no words (`(b) !`, `(b) ; explain`) no longer counts as an answer, and `(b) Other!` is the free-text one.
- Token usage panel: a changed row between the newest and the largest one is counted at once, not after 15 seconds.
- Hooks: a path or command which is no valid text (half a character) is refused on every system, on Windows too.
- Log search: excluded projects and topics stay out also behind long text, under another spelling or link of a folder, for tasks the ledger does not know yet and after a cut-off clean-up; an unreadable configuration file is an error.
- Windows: the names of side files kept for a moved or replaced project are shorter, so that they stay within the path limit.
- Windows: with registered projects, the code and document indexes are built again (the folder of the registry is in lower case; the refusal `index root must match the selected project` no longer appears).
- Windows: the log search and the search for session transcripts find a project folder written in another letter case.
- Windows without long paths: the side folder of a deeply nested folder gets a short name, so its files can be written.
- The file cache of a queue machine grew without a size limit and could fill a disk in memory.
- Work declared with `queue works` went on after its job was evicted, cancelled, timed out or lost; the queue ends it now. Containers are removed by their id and processes signalled only while number, start and group are the same; what cannot be told stays, with a line in the service's log.
- A reservation whose waiting process had ended kept its place until its time limit; it is given back within a minute.
- The SQLite panel lists every database of each project's index folder, among them the database of `log-search.py` (**Session logs**) with its query times; the file of another project stays hidden in a project's view.
- Java: classes and methods below a qualified annotation with arguments are indexed; methods of anonymous classes are no calls; calls in field initializers are found.
- Kotlin: base classes, type parameters, extension functions and calls of a one-line function to itself; in languages with braces a definition ends with its closing brace.
- The word "stop" in a message or a post no longer holds agent jobs or ends a chain; use `queue hold` or the buttons of the panel.
- The write check no longer takes the star of a Python argument list in the text of a script (`def f(a, *, b)`) for a file pattern of the settings.
- A queue reservation whose waiting process has ended but was not reaped by its parent is given back too.
- A queue machine without room for the folder of a job was left out for good, also after a retry; it is asked again after 10 minutes, and only a machine which may run the job counts as another one.
- `queue release` no longer turns a redo, or the approval of another picture with a note, into the consent an agent job waits for.
- `batch fit`, `batch run`: lines that patches add to `CHANGELOG.md` join under their version heading.
- `batch check` checks a patch made on top of earlier changes of its batch.
- `batch fit` no longer warns about an equal word in a file that does not use the removed name.
- `agent_kind_efforts.<provider>.review` applies to briefed reviews.
- A handed-over agent whose successor is registered counts as closed in `status-all`, `agent-done` and the task loop.
- Task drift counts only real differences: no entry for a task blocked on its own working agent, for a finished run with closed tasks whose process cannot be verified, or for a missing result of a run closed more than a day ago or with `agent-done --result`.
- The search hint names the full path of the search tool and the searched word.
- A job which needs a whole machine keeps room only against the jobs behind it in the order. A job put first (`queue first`, a higher priority) starts in a free place beside it, a background job too, also while the machine drains for it.
- A test of the queue's agent rows ran a signal at a process which was not its child and failed under the signal guard of the test boxes.
- A link named like a report or patch keeps the temporary folder. A file written late into a closed job's folder is no longer deleted. The lock file of a copy is never removed.
- `job-patch`: executable bits of group and others and of `base/` are checked, as is the mode a patch gives a new file; an incomplete record is refused; a record which cannot be saved leaves the former patch; only the checked bytes are accepted and joined; long names work; the umask is kept; a replaced run writes nothing.
- A patch made again under a name which differs in case only is joined.
- Similar questions: lists still without embeddings are asked again after a pause; a late refresh no longer replaces newer scores; a damaged row is made again.
- The test against phone widths sees viewport objects, short loop variables and loops over several lines.
- A reopened chat question without an answer record gets one; a task text set on an imported task is kept.
- The queue refuses to release an agent job of another installation.
- The topics of a question are read without loading every thread.
- A queued hook call keeps the project folder.
- A task link keeps the first request.
- A batch install checks and applies under one lock of the target.
- A missing model of the helper answers with the same short error on every provider.
- The agent work folder pattern no longer matches a script file.
- The unread inbox notice checks the master session again under its lock.
- git is started only by the git modules of the kit.
- The refusal texts name what to do.
- `coverage.sh`, `test-kit-linux.sh` and `ci-local-windows.py` say SKIP or FAIL plainly when their tool is missing.
- The write check of an agent no longer refuses a command that only names a master-only module or the git setting (a list of tests, a report, a text that Python code only edits); importing, loading, running, changing and calling them stays refused.
- The write check no longer ends with an error on a `cp` to a relative path in a folder that cannot be told.
- Copies and loops inside the own work folder and quoted search patterns are no longer refused.
- An agent's run no longer starts the shared index watcher of its state folder; an install restarts a running watcher of the project, also when the caller uses another state folder, leaves one stopped by hand as it is, and says what became of it when it cannot.
- A state file that could not be read is not overwritten until it has been read again, also when the same write is repeated.
- One script run with a damaged record or a report that fails does not hold up the reports of the other runs.
- `api.sqlite`: the connection of a thread is closed when the thread ends, with an unfinished write.
- A sub-agent's Python script is no longer refused as a settings change for a `*` in an operator context, a comment, a regular expression class or a patch marker line.
- A `for` loop over plain words which only reads a settings file counts as a read.
- Line counts of a patch: files with the same or a nested base name get their own counts.
- The reread guard sees a second change of a file within one second.
- The file lock check looks up the session process only for a claimed file.
- Clean-up keeps a work folder whose process record or lease cannot be read. The archive refuses a second report of the same name in a month and adds no rows twice after a failed rewrite. A log which its writer replaced is not cut.
- Batches: a change which fits only on top of a removed one leaves the batch with it; fault numbers are never given twice; the install puts in exactly the checked bytes and stops at a conflict.
- `copy-refresh` and `merge-patches` look at the permission bits too; `kit-restore` stops at an unfinished install; an installed file with a kept size and time is compared by its content.
- `heavy run` starts only when its slot is saved.
- Claude: a sub-agent whose end notice was written before it was asked for is shown as done; notices of a replaced transcript do not count; a damaged token count no longer stops the quota check; a refresh looks for a newer status line reading right before it saves; a transcript or log which grew and whose last read line is another one now is read again from the start.
- Gemini: usage figures which are no number are ignored; a transcript which could not be read once is read again for its sub-agents.
- A saved or asked-for compaction with an invalid time no longer stops the Context window panel.
- Self-compaction: a request by the marker ends with the session.
- Codex: the hook example also covers the tool name `shell_command`.
- A finished run whose launcher died before it could put the change on the list of joint reviews is put there by the next start of the job.
- Transcript discovery sees a rewritten file of the same size, and a longer folder name after a match at the end of the text; each project's cache file gets its own entries only.
- `brief` keeps a review limit named in the brief. Hook arguments which are no JSON object count as none. A setting which stands twice in the settings file is changed at the place that counts.
- Plugins: `api.sqlite` gives each thread its own connection; overlapping actions restore the output streams; the depth of `api.emit` counts per thread; a plugin folder may have brackets in its name.
- A ledger write that fails after its line was appended takes the line back before other readers are let in, whatever the error is; a line is never cut once its commit went through.
- `ledger-copies --restore` refuses parts of a revision which contradict each other or the whole line.
- `feedback-ledger.py`: a failed read under the lock no longer lets older data replace newer; two commands which find the same new item keep both changes; `verify` passes no item after a failed check whose output names none of them, and reads names in folders with spaces, commas or `.json` in their name.
- A failed read of the process registry or of the service records is never followed by a write of the empty result.
- Question details and task waits follow merged and superseded questions; `v_questions` shows a merged question as closed; `ledger-stats` counts a question as closed when it was closed.
- An author message longer than one output is printed in parts and counts as shown after the last one.
- Damaged inbox posts, a shortened list of ended agents, a new master during a service check, two agents of the same name in two installations and two leases of one millisecond are handled.
- Shared queue: a stop before the grant reaches the other machine, `status` shows the real order during a reservation, `--host=NAME` and `--until-pid=N` are accepted.
- A log cut by its size limit keeps what the script writes meanwhile; `caffeine` status checks that the process runs; the handover age keeps its time limit in folders without files; a configuration emptied on disk counts as changed.
- Usage and quota: unreadable statistics no longer count as 100 % left; model summaries, estimate caches, supplemental usage and cached-only checks corrected.
- Work folder cleanup keeps a folder it could not scan completely or whose copies registry is unreadable; system optimisations and todo-open corrected.
- Readers and search: fences, keys, lists, quotes and tags; literal "_" and "%" in names; index watcher clean-up.
- Dashboard: unread counts, task figures after a refresh, transcripts read in part, hook retries, failed thread starts, replaced ledgers.
- Queue: an older update no longer removes or brings back the note a waiting client reads; a confirmed start drops the "not confirmed" reason; a change of the metrics settings alone is published; the plan no longer changes the stored jobs; a queued agent job gets all its task numbers.
- A replaced status file is read again; collecting a report never replaces one written meanwhile; a status file moved during a check no longer stops the check or a batch close; `close-status --all` refuses a non-finite `--min-hours` and counts only files it closed.
- Workflow usage that could not be read is asked again, and the read budget is a limit; a refused half of an overrun review is queued at the next settlement; one half-context reminder per crossing.
- The facts cache keeps its limit in memory; a too deeply nested statistics line is skipped; the last moment of a five-minute step is counted; `queue next --task ,` is a usage error.
- macOS: an input/output error of the full disk flush is reported instead of being hidden by the weaker `fsync`; that one is used only where the file system has no full flush.
- Two processes which write the same `q-message` at once save it once; the second is refused.
- The queue's look at a provider's saved figures no longer switches the live checks of other threads off.
- One missing row of the process table no longer marks a running process as ended in `proc-wait`, at a claim or when reports are closed.
- A stop of a process tree, the last signal to a queue job's group and `shared-queue.py hold --until-pid` no longer follow a process number to the next process that gets it; a zombie no longer keeps such a hold.
- Windows: a process that ended with exit code 259 no longer counts as running.
- A transcript replaced by another file of the same size and time is read again.
- A question about process number 0 no longer answers with another process where `ps` gives the table.
- A task waits for the answer to the latest request: neither an earlier answer nor a word of the user about a message for information releases it.
- An approval counts only when the decision or the whole text of the answer approves; a text which only begins with "Approved" does not.
- A question changed into information closes by itself after the full time from that change, not from the day it was asked.
- A damaged record of what a session was shown shows the user's message again from its start and stops no command.
- A ledger write that a full disk cut short and that could not be taken back says "nothing was saved" when only a part of the line is there.
- Session statistics saved under an older name of a neighbouring transcript folder are replaced, not counted twice; transcripts of one name from two providers keep a row each.
- One save can change the hard limit and the safety-net size together.
- The provider which is the last one for reviews cannot be switched off.
- The number of waiting reviews counts jobs recorded before the review mark in any spelling; a reset time behind the year 9999 no longer stops the Context window panel.
- The SQLite panel lists an index folder on another Windows drive.
- A list of similar questions keeps the entries of a run which read later events. The watcher of the question search reads a ledger line which was unfinished at its first look.

### Tests

- The kit's tests cannot change a database or state file of the kit outside the folder made for the test, nor open a database there; links are judged by their target, and plain Python children are guarded too (not with `-I`, `-E` or `-S` unless they import the kit).
- New tests of these faults, of the programs the kit starts, of the CI list, of the offline page, of skipped harnesses and of the refusal texts. The check of the started programs runs with the integration tests.
- Fixed a test that depended on a second boundary.
- The release line check accepts `## X.Y.Z - unreleased` above the first release when X.Y.Z is higher than `VERSION`.

## 15.11.0 - 2026-12-28

Upgrade: install, restart the services and the dashboard, reload open pages. Records of 15.10.0 are read, settings and saved layouts stay, no state format changes. A script or plugin of yours which runs `master.py ci-timings-import`, reads a removed dashboard field or calls `platform_compat.worker_command`, `suspend_worker` or `pid_is_keepawake` must drop that use.

### Added

- `job-patch base|make|check`: a job's `base/` and `tree/` are made with a recorded fingerprint, and its patch is written and checked by the kit. The brief template ends with these steps.
- `master.py outside` shows for each folder what may be deleted of a closed job; `outside --apply` (claimed master) deletes it.
- `.smk-ignore` in the top folder of a project (written like a `.gitignore`) names folders and files which searches skip: the kit's code and documentation indexes, and `rg` of started agents and of Claude sessions.

### Changed

- Queue: a job which needs a whole machine holds it as soon as it is first in line for it, without waiting `starve_minutes` or for fewer waiting jobs. A shorter job fills the gap only when it ends, by its `--minutes`, before the running jobs do. `queue status` names the machine that runs empty.
- `claim` adopts the services of the master before when the same kit version started them; they are no longer restarted.
- A master name which claims again within 30 minutes keeps its queued agent jobs free. Otherwise `claim` prints one command which releases the jobs it holds. `queue release` takes several job numbers.
- `agent-done` also deletes the copy of a closed job below its work folder when every file is as it was at the start. An added, changed or deleted file, a link, a running process, an open question or a waiting status keeps it, and the line says why.
- `agent-done` keeps a temporary folder that holds a patch, a report (`*.md`, `report*`) or a link that leads outside.
- The tests check the dashboard at desktop width only (1280 px); a test refuses a phone width.
- The usage and help of `report --by` name every section the command accepts, `provider` included.
- The dashboard builds the common options of a new task (title, category, provider limit) in one place for `t-reg` and `t-add`.
- Briefs no longer prescribe which tool edits source files.
- "Token Usage 1" is now "Token Usage", the only token chart; its range choice is unchanged (24 h, 7 d, 14 d, 30 d).
- Panel ids of older versions in a saved layout are left out without a message.
- The dashboard no longer computes the figures only the removed panels showed, so `dashboard.py --json` no longer has `totals`, `by_activity`, `activity_ranges`, `tokens_by_task_group`, `tokens_by_agent`, `tokens_by_agent_over_window`, `token_totals` and `file_locks`.
- Similar questions: questions last updated more than 7 days before the oldest of the open question and its merged ones are not suggested, nor are pairs compared by embeddings scoring below the new setting `questions.similar_min_score` (default 0.85).

### Removed

- The command `ci-timings-import`. Records already imported stay in the state folder; the panel which showed them is removed too.
- The plugin helpers `platform_compat.worker_command`, `suspend_worker` and `pid_is_keepawake`.
- Dashboard API fields which the page did not read: `avg_probe_ms`, `total_indexes`, `total_size_bytes`, `total_wasted_bytes` and `dbs[].mtime_epoch` of the SQLite panel; `providers[].hooks_file` of the providers panel.
- Optional arguments of seven internal functions which no caller passed.
- Dashboard panels Token Usage 2, Tokens by task group, Tokens by agent, Efficiency, Activities, Safety refusals by agent, Test and CI durations, Processes and File locks, with their `GET /panels` ids. Refusal records, file locks, the process register, token records, limits, costs, timing records and the `master.py` commands for them stay.

### Fixed

- The daily check reads the `faults.md` files of the work folders of every project, not only of the home project, and takes the place of a `file:line | failure | severity | proof` line from its first cell.
- `agent-done` and `merge-copies` refuse a patch hand-over that is empty or missing although `tree/` has changes, does not apply to `base/` or does not give `tree/`, or whose `base/` changed after the copy. A job with hand-made `base/`, `tree/` and a patch file has no fingerprint and is refused: check it and use `--force`.
- Queue: a review with `--context-limit max` or `max-window` reaches the launcher without `--context-reason`, so a launcher which does not know that option no longer refuses it.
- An agent job of the queue whose run was ended from outside (a signal, or no result) is put back once, with a post to the master, instead of ending as failed.
- The queue service and detached agents ignore SIGHUP.
- A merged question with an unread plain message is no longer listed among the open questions or shown as "Answered": it shows only under closed questions and as a tab of the question it was merged into.
- A merged question never shows as news and has no bookmark button; its bookmark is one of the question it was merged into.
- The note after a merge says "still asks the author for a choice" only for a question which is open and was never answered, or whose last request offers a choice.
- `q-show N` also prints older author messages which the session was not shown yet, so the next write into the question is not refused for them.
- A queue job which waits for a merged question (`--when Qn`) waits for the question it was merged into; a choice condition (`Qn=a`) of a question merged unanswered is reported, not carried over.
- A merge no longer blocks a task again whose wait for the merged question was already over.
- The keep-awake test waits for its stand-in program to write its arguments.
- `dashboard.py --json` no longer ends with `TypeError` in a kit with registered projects: internal keys of the snapshot are not printed.

## 15.10.0 - 2026-12-28

Upgrade: let the queue run empty, install, restart the services and run `master.py next reset` once; records of 15.9.1 are read, no state format changes. New jobs get `.smk/agents/JOB`: to use it, remove `tooling.agent_cache_dir` and name that folder in `tooling.old_agent_dirs`. The write check is on for agents started by `agent-run` and for the claimed master: name places the master needs in `work_zone.master_write`. Files in `.smk/tmp` are no longer deleted by age. A `queue add` of kind `test` needs `--background` or `--why-main TEXT`; a script which needs a machine alone uses `--alone`. The Review context limit is `max` by default, and a role without a chosen prompt cache lifetime gets 1 hour. `agent-done` refuses a finished job without what its brief asks for, and `batch passed` needs planted faults in every change. Up to three suggestion questions a day can appear; `"daily_check": {"enabled": false}` switches them off.

### Security

- A project whose kit settings let the master commit through `master.py git-commit` no longer takes a one-use Git permit: `git-gate open` refuses, and a permit that is still there does not count.
- Elsewhere a permit covers only a plain save or upload (`-m`, `-F`, `-a`, `-q`, paths; `-q`, `-u`, a remote's name, one branch or tag). Forced, deleting, mirroring, amending, hook-skipping forms and an address as the remote stay refused.
- Every host's tool call is read into the same form before a check sees it: shell calls as `Bash` with `command` (also a word list and `sh -c TEXT`), new files as `Write`, changes as `Edit`. Plugins get a patch as one call per file.

### Added

- Work folders of agent jobs in `.smk/agents/JOB` of their project, temporary files in `JOB/tmp` for the agent and all it starts.
- Write check for agents and the master; shared copies (`cp -c`, reflink) only into `.smk`. `copy`, `brief --write`, `merge-patches`, `merge-copies --target`, `state-rebuild --to` and `--work-dir` refuse targets outside the allowed places.
- Check that `.smk` is out of the system backup, the file index and the editors: warning with an Apply button in the Context window panel, `master.py exclude-check` and `kit_cli.py exclude-check` (exit 1 when open), one inbox item per project about its editor settings.
- `master.py disk-use` and `outside`; disk use of work files in the dashboard.
- Questions: merge questions of one project ("Similar questions" and "Merge with..." in the question dialog, `q-merge` for the master). The merged question is closed and read as a tab of the open one; waiting tasks follow. There is no undo.
- Questions: "Split" beside "Send", `q-split` for the master; `q-similar` lists or names similar questions.
- Queue: `queue add --alone` gives a job a machine for itself, the same as `--cpus all`; together with `--cpus N` only a machine with N processors or more. Not with `--background`.
- Queue: `queue add --why-main TEXT` says why a job cannot run in the background; `queue show`, `queue status` and the Queue panel name it. Setting `queue.require_why_main` (default: kind `test`): a main job of these kinds without a reason of 15 letters or more is refused.
- Queue: `queue works ID CONTAINER|pgid:N` names what does the work of a held place; the machine metrics then read that container or process group and report a quiet job from its use. A held place without a name is not checked.
- Queue settings: `drain_when_waiting` (8), `fair_agents` (1), `held_wait_minutes` (10), and `in_order` (off): the first machine of the list with room takes a job, instead of the machine with the earliest end.
- Queue: a short record of the finished jobs it drops (`ended.jsonl`, 8 days).
- `--context-limit max-window`, or a number up to the largest window of the model (Codex: from its models file, else the table of the kit), also for `queue agent`.
- A `review` role with its own context limit (Providers, Limits; `review_context` or `context_cap.review`). A smaller limit of one review needs `--context-reason TEXT`.
- Settings `reviews.prefer_codex` (off) and `reviews.repeat_on_overrun` (on): a review whose context overran does not pass; a joint one is queued again in two parts.
- Joint reviews are bounded by `batch.review_max_kb` (300) and `batch.review_max_files` (100): `batch review N` refuses a larger group and names the split, `batch review N --split` writes the orders for it. A single change above the limits gets a warning.
- Every review agent writes `faults.md` in its work folder; a report with faults beside an empty file is not accepted. `brief --continue` names that file.
- Daily check of where time and tokens went in the last 7 days (queue waits, idle machines, repeated and slow runs, lost agent runs, handoffs, files with repeated review faults, unused batch review), with at most three suggestions as questions: do it, later, no. An accepted one is measured again a week after its task is done. `master.py daily-check [--all] [--run]`.
- `merge-patches` merges a patch three-way from its start version (`NAME.start/`, saved by `agent-done`) when its hunks do not fit; a conflict writes nothing, `--into NEWDIR` writes it with markers. Remembered solutions of conflicts (`merge-memory`) are used only for exactly the same conflict.
- `next`: each finished patch is joined to a next version; running agents whose copy changed one of its code files get a message (`copies.next`). `merge-check` reports added lines which are lost and removed lines which are back.
- A hint, once per session, at a search through the conversation logs of a provider, in projects which have `tools/search/log-search.py`.

### Changed

- `agent-done` deletes the temporary folder that `agent-run` made for a closed job; its copies, reports, patches and pictures stay.
- `agent-done` refuses a finished job whose status file lacks the `Hard rules read:` line or whose kept report lacks the report fields of the brief; `--force` or `--result bad|partial` closes it.
- `batch.review_group` is 8 by default (was 4).
- `batch passed` needs planted faults above 0 in every reviewed change, each caught or accepted: `batch review N --done JOB=P/C --accept "JOB=missed fault | why"`. Counts recorded by an earlier kit and passed batches stay valid.
- A task or queue job waiting on a question stays blocked when the question is closed without an answer to the master's request (`q-done`, dashboard, a replacement not yet answered), also for closures made before the upgrade. After a yes given elsewhere: `t-set N --after none`.
- `docs_first`: a lookup frees only the project it was made for.
- A `Keywords:` line needs 5 to 10 terms (3 to 15 before).
- The default prompt cache lifetime of a role without a choice is 1 hour. Cost estimates apply the long-context rates of a model above 272,000 input tokens.
- Queue: a machine with room starts the next job that fits it. One machine at a time drains, only for a main job which needs all of its processors, while fewer than `drain_when_waiting` jobs wait or after 90 minutes; other jobs pass when they end in time. A job no longer waits for a busy machine while another has room.
- Queue: among background jobs of the same priority the one whose agent has the fewest jobs running starts first, then the oldest. `fair_agents` 0: the oldest.
- Queue: a word of a command longer than 3000 bytes is stored once in `blobs/` beside the queue file and named in the job; the file stays small and each change of it is faster.
- Queue: a job with `--key` stores no run time under its title.
- Queue: a client that waits (`queue add --wait`, `queue wait ID`) replaces itself by a small process, which reads the log and an end note of the job (`logs/ID.end`) instead of the queue file: about 6 MB instead of 60 to 75 MB for each waiting job with a queue file of 13 MB. Process number, output and exit codes stay. On Windows the client stays and reads the queue only when a note beside it (`queue.json.live`) cannot tell that the job is unfinished.
- The index watcher reads each folder once for the code and the documentation index of a project and resolves its real path once.

### Fixed

- Queue: a main job which takes all processors of a machine no longer starts beside background jobs, and no background job starts beside it.
- Queue: a background job which waited past `wait_bound_minutes` is no longer passed by younger ones which take the memory it waits for.
- Queue: a waiting job records the true reason of its wait; "room kept for another job" is noted only where it would start otherwise.
- Queue: an agent job which ended with `STATUS: DONE` and posted to the master counts as done once the posts are read, and its followers start. It stayed failed. `queue release ID` accepts such a condition at once.
- An agent start has one run record: the start takes over the record of a registration under which nothing was started, also from the queue. A start with `--run-id` keeps the ID it was given.
- Records: an edited default of an imported question shows; the estimated price does not depend on which model wrote last; a command for tasks refuses a question reference and the other way round; a ledger database which cannot be written or is damaged says what happened and what to do; a killed rebuild leaves no file behind; a locked or unreadable earlier database neither blocks without end nor counts as absent; a full disk or damage cuts the started line back.
- Briefs and rules: a list of kinds gives the tagged rules; more forms of the kinds line are read; a project's instruction file is given without a host file; the text which names the job (mailbox, pitfalls, low-reserve instructions) comes after the fixed text; the job name is found without the date of its status file.
- Copies and patches: an interrupted installation keeps the originals and names them; a file another writer made meanwhile is not replaced; a stopped rename which changes only letter case is finished; a save during such a rename stays.
- Sessions and agents: an unreadable server key is not replaced; a work folder stays while the registry cannot be read or a worker is below it; a dead file claim does not hide a live one of an older kit; unknown claims show in every project; a report written during a forced collection stays.
- A guarded name in a stored note, a printed text or a read-only pipeline is data; the rest of the line is still checked.
- The install gate judges the files that a shell line writes. New refusals: `touch`, `rm`, `sed -i`, `curl -o` and similar in a gated folder. No longer refused: a gated folder that is only named or read.
- The Codex patch hook accepts a tool input which is not an object; `agent-done` of an unregistered name works before the state folder exists.
- Hooks and dashboard: two unrelated commands on one line are judged apart by the install gate; `make` with further targets is not taken for a cleaning run; settings which cannot be read a second time keep the projects; enabling a provider fills its missing default rules; a refreshed row drops an old running time; the quota answer without a forced refresh reuses the last look at the transcripts.

### Removed

- The clean-up of `.smk/tmp` by age.

## 15.9.1 - 2026-12-28

Upgrade: install and restart the services. No state format changes.

### Fixed

- A write which is refused before its line is appended because the database stays busy says that nothing was saved, also on the first write of a new ledger. It could report that the text file could not be cut back and that the command must not be repeated.
- Smoke tests of a write beside a reader follow the order of the write: the database is locked before the line is appended.

## 15.9.0 - 2026-12-28

Upgrade: install and restart the services. No state format changes; records of 15.8.0 are read. An inbox alarm can appear once after the upgrade. A project with `master_orchestrate` `investigate` set to `refuse` also sets `inline` to `refuse`. Read access for other people is off until a person is added. Write waiting continuation briefs of 15.8.0 again with `brief JOB --continue`.

### Added

- Short and long tasks have their own start setting per provider (`agent_launch_modes`, one mode or `short` and `long`), shown side by side in **Model tiers**; `--length short|long` at `brief`, `brief-launch`, `agent-run` and `queue agent`, else by the job's kind (of several tasks: all their kinds). A short Claude Code process asks for the 5 minute prompt cache unless the user chose a lifetime.
- Script buttons of questions start at normal priority and, on macOS, outside the background state.
- Read-only access for other people through ssh, off until a person is added: `master.py gate`, `person-add`, `person-list`, `person-off`, `gate-log` (INSTRUCTIONS.md "Read access for other people"). A person's key starts only the gate, which answers a fixed list of searches, `query` and the vector export for the named projects. `gate_leave_out` keeps files of a project back; the log holds no text of the caller. A record which names no project is not shown to anybody else (a finding without a task, recorded before this version, among them), and `query` of another person is built at every call.
- `master_orchestrate`: setting `inline` (`off`, `hint`, `refuse`; default `hint`) for here-document and `-c` programs of the master longer than `inline_lines`. The refusal names the two ways: give the work to an agent, or `master-allow` for an urgent case.
- **Apply** beside the lines of the page which ask for `ledger-copies`, `task-loop start` and `perf`: the command stays visible, a preview comes first, only these commands are run, and the output and exit code are shown.
- The Queue panel offers **Give up** (`queue cancel ID --give-up`), with a confirmation, for a job whose start is not confirmed or whose machine does not answer.
- Instructions and agent ground rules: a command which the user is asked to run comes with an Apply button where possible.

### Removed

- The **Guard savings** section of the Efficiency panel, its option, the `savings` panel of the dashboard API and `guard_savings` in `dashboard.py --json`. A saved view, an older page or a list of panels which still names it is ignored. The guard events are recorded as before.

### Changed

- Fixed parts of a prompt first: `agent-run`, `brief-launch` and `agent-brief-hook.py` refuse a brief whose rules line comes after the task, or has a date, time, task number, work folder or the job name before it; a late status or report form, or one of these in a title on line 1, gives a hint. `agent-run` reports when the fixed part changed (naming the file) or the first request read much less from the cache than usual, and keeps the first request's cache tokens in the agent's record. The brief template has the standing text first and the job after it. Default rule added to both `hard-rules.md` templates; existing rule files are not changed.
- Claude jobs of `agent-run` start with the rules and project files in the system prompt, byte-equal for one project and kind, so that they come from the prompt cache; a launched agent gets no handover (INSTRUCTIONS.md "Fixed part of a Claude job").
- Provider defaults of a new installation (complexity, instructions, role limits of Claude Code, Codex and Gemini), also set by **Load default rules**. Saved values stay. Without a saved or configured quota threshold the kit now warns at 5% and skips at 2% (before: 20% and 5%).
- Enabling a provider in the dashboard that has neither instructions nor a complexity fills its rules and keeps its other saved values.
- Built-in start of Codex agents for long tasks is a separate process (short tasks: `native_fresh` as before). `settings.agent_launch_modes` of the dashboard API is `{short, long}` per provider; a saved single mode counts for both.
- Tests: the files for project names, question flow, ledger facts, self-compaction and session statistics run faster (own small data, commands inside the test process, the first failure ends the file). Two database folder tests no longer depend on load or on the location of `TMPDIR`, and the install migration test passes with `TMPDIR` inside a repository.
- `master_orchestrate`: long inline programs no longer follow `investigate`. A project with `investigate` set to `refuse` sets `inline` to `refuse` to keep refusing them.
- `queue cancel` of an agent job can end the run of a launcher of the settings (`launchers`) after it has ended or detached: the launcher gets `SMK_QUEUE_RUN_ID`, and `agent-run` registers its first run under it. Before a process is ended, the run id of the start, the run id of the run seen and of its record, the process id and the start time must match; a process id alone proves nothing, so a run with another run id is left and the row says so. A launcher that does not take the variable over behaves as before.

### Fixed

- `merge-copies` keeps a file whose name differs between copy and target only in the Unicode form of an accent; a case-only rename works where the file system knows no never-replacing rename.
- The prompt order check accepts the kit's own project and repository lines; a `CLAUDE.md` which is not UTF-8 no longer stops agent starts.
- A live external worker keeps its file claims; the ledger file can be repaired while the claims cannot be read; a full disk leaves no empty lease file.
- The Gemini launch refuses a 5-hour quota below 2 %, like the default threshold.
- Processor time of the services: the queue parses and encodes only the changed contents of its job file; the watchdog of the task loop reads the process table twice instead of four times and lists each folder once for all agents; the example `task_progress` plugin lists each folder once too.
- `q-add`, `q-reply`, `q-write`, `q-action`: the text after `--` is never read as a script argument, several paths after one `--picture` are all pictures, script arguments end at the next option of the command, and a text beginning with a file's path or a long or multi-line script argument is refused with nothing stored.
- Open dashboard: the tasks panel is sent again only when something other than the passing of time changed; elapsed times and next dates arrive alone.
- Memory of the dashboard and the services: a new transcript is read a block at a time instead of as a whole, and the session statistics kept between requests hold their large fields packed and are extended by the appended lines. Ledger snapshot files are compared by digest and no longer stay in memory.
- `master_orchestrate`: the lines of a `-c` or `-e` program are counted; it was read as one line and never counted as long.
- `q-show` reads the one question from its own records instead of projecting the whole ledger four times.
- Every prompt: the provider usage parses only the session statistics appended since the last prompt.
- Hooks and agent watchdog no longer read the status files of finished registry entries.
- merge-copies: an unreadable folder or file of a copy stops the run instead of counting as deleted or unchanged.
- merge-copies, copy-refresh: folders added to copies.ignore after the copy are not reported as deleted.
- merge-copies: an unreadable target file stops the merge instead of being replaced.
- merge-copies, merge-patches: one writer per target at a time; every file is checked against the planned content before it is written.
- merge-copies: an edit with a restored modification time is found by the change time.
- copy-refresh: its journal no longer shares a path with the base archive of a job named JOB.next.
- merge-patches: a write that fails in the middle stops the merge; the message names the files already changed and the folder with the originals. Nothing is put back automatically.
- projects add: a settings file that cannot be parsed is not changed; concurrent adds keep both entries.
- queue: an old service is stopped only when the recorded start of its process matches.
- queue: output files are fetched into private files, checked for their length and published only while the run is active.
- queue: a changed input file with a restored modification time is sent again.
- queue: `release` acts only on rows of the own installation; reminders wait for the installation that made them.
- queue: `--when "job N"` of a failed agent job is not met by an earlier run of the same name.
- queue: a forward step of the wall clock does not expire a running job.
- queue: a queue file without a job list is left unchanged; a takeover renumbers "job N" conditions.
- queue: background jobs honour needs_power; a quoted path with spaces in a brief stays whole.
- queue metrics: no hang alarm for jobs that only hold a place (QUEUE_HOLD=1).
- Keep-awake: a process is taken as the recorded one only with its start time; a failed end keeps the record.
- Leases: a deadline on the monotonic clock; creating and writing a lease is one step under the guard.
- Test machine queue: an unreadable file is retried, never set aside; a cancelled job gets no grant and does not start; a failed background holder releases and reports.
- File claims: entries carry the process start time; an interrupted migration keeps the old file.
- Server records: key and record writes under a file lock; queued writes keep their order.
- Server guard: an adopted server that died is noticed.
- Self-compaction: one guard lock per session.
- Script runs: a failed chat line is retried with a delay.
- Disk guard: a word behind a flag without value is a target.
- Hooks: served children reap their own children; agent and master ownership checked against live processes; all paths of an edit or patch are gated; each command of a shell line is judged alone; stop chains are kept per session; snapshot writes are locked.
- Write places: remote syntax only for rsync; many folders are not expanded.
- Dashboard: queued writes of another project are not run; child output is read to its end and cut; receipts are read from the file under a lock; an unknown task creation result is reported; the port bind has a deadline; chat rows are filtered by project; question collection errors are shown; a damaged metrics database is told apart from a busy one.
- Search: a new copy prefix removes only the two index files; an interrupted first scan can be repeated; another program's database is not changed; a file whose parser failed is read again.
- ledger: a cut-off history line no longer counts as a saved request
- ledger: a saved request is found in sealed history when the database is missing, damaged or behind
- ledger: history comparison checks a complete last revision that has no newline
- ledger: restore publishes without overwriting a file made during the copy
- ledger: a reader never sees a revision whose database commit fails; a changed earlier line refreshes warm readers
- ledger: status, pause, resume and release marks are refused for a task closed meanwhile
- ledger: edits of imported tasks and questions show in the views
- ledger: a picture added after pictures were replaced stays visible
- ledger: a closed question thread no longer asks for a reply
- base: case-only rename never overwrites a file made meanwhile; the no-hardlink move never keeps a partial copy
- base: a cycle of reused process ids no longer hangs the descendant walk
- base: the inbox does not reuse post numbers after the unread tail was lost; archiving damaged lines keeps numbers
- usage: quota counts projects apart; a non-finite probe value is an error; a damaged price entry no longer opens a blocked provider
- usage: a session is priced per model of its requests; an older collector result does not replace a newer one
- usage: acknowledging one context snapshot leaves a newer one pending
- usage: the Claude usage check waits longer, so a loaded machine still stores the new value
- providers: two damaged copies of one second are both kept; a damaged settings file stays in place
- providers: a line separator character inside a transcript string no longer splits the record
- providers: a replaced transcript is read again for its folder and mentions
- readers: unpaired or paired surrogate escapes in entry texts are made valid
- Archive rechecks the registry and the keep-list under the guard before it removes a work folder.
- The after-demo watcher records a missing working directory as a failure instead of running the command in the project folder.
- An unreadable or damaged workflow record is no longer replaced without a backup.
- A failed read of the after-demo queue no longer empties it.
- The strict keep-list fails on an unreadable status folder or report.
- Archive also honors a hold on the registered report name.
- The keep-list matches short and unhyphenated job names in open questions.
- Job names with the removal prefix are refused; only real removal folders are purged.
- A forced status collection verifies the backup of the earlier report before it replaces it.
- agent-done for an unregistered name does not close a run registered meanwhile.
- agent-done keeps the file claims of a live external worker.
- brief --continue releases earlier claims only after the new registration.
- The after-demo watcher waits while the identity of its process is unknown.
- agent-add refuses a run ID of another job before it saves anything.
- Recovery moves the receipt of a dead external worker out of the way.
- A task link keeps the detached mode and mailbox token of a run.
- brief --register-only fails when the registration fails.
- A forwarded report names FAILED also for a decorated status line.
- The listener raises an alarm for a failed run that ends with a good status line.
- Archived reports of home jobs are found without added projects.
- brief --continue refuses a decorated STATUS: DONE.
- The listener reads start times with a UTC offset.
- Messages stranded by an interrupted follow-up become unconfirmed, with a warning.
- A task-only workflow scan no longer drops a booked run with unread usage.
- Interleaved usage records of one message are counted once.
- doc-search: a database with other tables is refused before anything is written (unless --force-root); the schema is created in one transaction.
- moved rebuild: builds in a new file with a kit-only name; a file named <db>.new is no longer removed; a foreign document database is not replaced.
- vectors export: a file which appeared or changed during the export is not replaced.
- t-pause --project/--unassigned: a task number list is refused, not read as the reason.
- t-* and q-* commands: a number with the other kind's letter is refused.
- close-status: --dry-run works like --dry (--auto, --all); an unknown --auto option is refused.
- keywords: an unreadable document keeps its task, and --check returns 1.
- search: brackets in the project folder name are literal (documents and sources).
- search queries: read one snapshot and refuse an index built from another folder; helper index does the same.
- helper: the lock is checked, taken over and released under a guard lock.
- helper: an HTTP error keeps the status code only, no server text.
- queue: `release all` lifts only the holds which exist when it starts; hold files are kept, so another installation and a stop made meanwhile stay held.
- queue: outputs are put into place only when all of them have arrived; when one cannot be written, the message names those already in place.
- File claims: a read never changes or removes the claims file of a kit before 15.0.0; the next write moves it into the database, as before.
- File claims that cannot be read (locked or unreadable database or old file) refuse the command and block a guarded edit with a message to try again; they no longer count as no claims.
- Ledger database: only a database which SQLite proves damaged is replaced, and it keeps its place until the new one is complete; its copy is `NAME.bad-TIME`. A read error or a full disk leaves it as it is.
- merge-copies, copy-refresh: only a file missing in a complete listing counts as deleted; a file or folder that vanishes meanwhile stops the command, also one with a second hard link.
- A changed letter case of a file or folder is one rename of the system that never replaces, without a temporary folder; a file system that cannot do it refuses, and the entry keeps its name.
- merge-patches: a new folder is refused when another writer makes a folder or link of that name meanwhile.
- An agent run is closed only by its recorded exit: a failure recorded after its DONE line was reported is told too.
- Search: the databases carry a mark of the kit; a database without the mark is used only when its tables, columns and indexes are exactly those of an earlier kit.

## 15.8.0 - 2026-12-27

Upgrade: install and restart the services. No state format changes; records of 15.7.0 are read. Let the queue run empty before upgrading and before going back to 15.7.0. See the notes under **Changed**.

### Added

- **Queue grooming:** all waiting jobs are planned together over all machines, on every change and at least every 30 seconds. The plan keeps machines from standing idle while jobs wait, then shortens waits. After `wait_bound_minutes` (60) the oldest waiting job starts before any other.
- `queue add --cpus all` takes all the processors of the machine the job gets. Run times are also estimated from earlier runs of the same title.
- The queue panel shows each machine's idle processor hours while jobs waited, last 24 hours.
- `t-done` and `t-prerelease` write one message into every question linked to the task, without changing the state of the question; `--quiet-questions "why"` leaves it out.
- `q-reply --note` and `q-write --note`: a plain message into a question of any state.
- `--task N[,N]` on `q-reply` and `q-write` links the tasks; a warning when a message announces a later one and no open task is linked.
- `q-promises`: questions with an announced message which no open task will send.
- The Context window panel shows a hint for each of `rg`, `ugrep`, `ast-grep` and `hyperfine` that is not found, with the install command of the system. On macOS (Homebrew) and Windows (winget), **Apply** shows the command and, on a second press, runs it; the panel shows the output and exit code. On Linux the command is only shown. `"tool_hints": false` turns the hints off. The kit does not use these tools.
- A report line `QUESTIONS: decided`, written by the master, releases the jobs which wait for a report that asked something.

### Changed

- **Machine wishes:** `queue add --prefer M,..` may be changed by the plan. `--only M,..` binds only with `--why-only TEXT`; without a reason it counts as `--prefer`. Upgrade: give `--why-only` to jobs which must stay on a machine (or use `--needs`). The job and the page say "moved from X to Y, why".
- `q-write` on a question which waits for the author replaces the master's open message only with `--replace`; without it the command is refused. Upgrade: add `--replace` to scripts which edit a question this way.
- `--mem` is the least a queue job is planned with; a measured memory peak only raises it. A job with `--mem` above 0 does not start where the free memory cannot be read.
- A queue job with a confirmed start whose machine stops answering, or leaves the machine list, stays with it until it answers, its time limit plus `lost_after` has passed, or `queue cancel ID --give-up`; a cancel waits for the same. A `--repeatable` job waits again at once, a `--repeatable` reservation only when the process waiting for it has ended.
- The hard-rules templates ask only light and mid tier models for minimal code changes (rule 20); top and deep tier models may refactor within the scope of the task. An upgrade does not change the rule files of installed projects.
- `--task` of `q-reply` / `q-write` takes task numbers only; `q-write --note` saves the message and its links in one write.
- A queue job which only holds room (`QUEUE_HOLD=1`) is no longer counted as failed when it is released with a non-zero exit code (it ends as done and keeps the code) or reaches its time limit (cancelled: the reservation expired).
- A command option which needs a value no longer takes the next `--option` as that value; the command is refused and nothing changes.
- `queue status` says when hanging jobs are not watched on a macOS machine.
- Question search in the dashboard shows the keyword hits at once and the combined ranking after them, says that it is working, and ends the request when the text changes or the dialog closes. While the server still finishes an earlier search, the page asks again.

### Fixed

- The watchdog gives an agent's launch scripts five minutes to exit after completion. Other programs in its work folder are reported on the first scan.
- On Windows, keep-awake holds the system and display requests in the waiting Python thread and clears them when the wait ends.
- `queue cancel` of an agent job ends the launcher which the queue started itself while it runs in the foreground, and the row says so. Once that launcher has ended or detached, a process is ended only when its run id, start time and process id are ones the queue saw (a launcher of the settings gets no run id); else nothing is ended and the row says so: end the agent by hand.
- Two equal reservations of one agent are no longer merged into one job.
- Background jobs no longer take the machine which is drained for a job that waited past `starve_minutes`.
- A `SMK_QUEUE_DIR` which ends with a slash or "/." keeps the machine metrics beside the real folder.
- A last-resort machine which is drained takes no background job.
- The text after `--quiet-questions` is its reason also when other options follow it.
- A task reopened and completed again while a message was saved no longer leaves the old result after the new one.
- `q-promises` counts a message written with `--replace` as the newest one.
- The hidden dashboard page does not ask a busy question search again.
- A background job starts also where its priority cannot be lowered further.
- A detaching agent launcher which returns 0 is no longer reported as "start not confirmed".
- The "quiet job" finding counts the processes which a job starts in a process group of their own.
- With a queue folder reached through a link, the machine metrics stay beside the real folder.
- The dashboard and the queue service use less processor time: the progress history reads only appended lines, the task owner is checked once per request, and the queue file is not rewritten for a running job without news.
- The tests share one fixture command line helper, so compiled kit modules are reused between runs.

## 15.7.0 - 2026-12-26

### Added

- The plugin `master_orchestrate` is on for new projects (first install). Existing projects are not changed: copy `session-master-kit/tools/plugins/master_orchestrate.py` into `session-master-kit/plugins/` to switch it on; a new project switches it off with `"plugins": {"disabled": ["master_orchestrate"]}`.
- Three default rules in both `hard-rules.md` templates, with the exact commands: the master delegates; every rule is enforced by a tool, a test or a script, if possible, and names its check; agents read the docs of their area before a change. Upgrade: existing rule files are not changed; a project may copy the three rules.
- Setting `docs_first`: a sub-agent's first change of a code file is refused until its session has searched with `doc-search.py` / `code-search.py` or opened a document of `docs/` (INSTRUCTIONS.md "Docs first"). On for new projects. Upgrade: unchanged; set `"docs_first": true` to switch it on.
- Example plugin `master_orchestrate`: hooks that keep the master session to orchestration (no code, no picture analysis, a hint for long investigation), with a logged exception `master-allow`. Claude Code and Codex.
- Machine metrics: the queue samples every machine about every 15 seconds over the connection it already holds (processors, memory, pressure, temperature, network, operations, KB and milliseconds of each disk, use of each running job), with the names and units of Node Exporter, and keeps the samples in `machine/metrics.sqlite` (2 days, averages of 5 minutes for 60 days). Findings (idle while jobs wait, disk wait, slow disk, quiet job, memory or swap short, not reachable, hot) reach the master's inbox once each. The panel "Machines and queue" shows curves for 1 hour, 24 hours and 7 days; `GET /queue/metrics`; an optional `/metrics` page in the Prometheus text format. Settings: `machine.metrics`.
- Job queue: for every waiting job the reason it does not start, with the time summed per reason (`queue show`, `queue status`, the panel; `waits` and `wait_seconds` in `GET /queue`). A sent tree's checksum is recorded.
- Job queue: the run times and measured use (processor, memory, disk) of successful runs are kept. From them the queue predicts the run time on each machine, picks the machine where a job ends first (among about equal ones the best fit), orders jobs of one priority by a plan with a wait bound, and lets a last-resort machine take a short or disk job where it is clearly the best.
- `queue add --background`: a job that fills spare capacity. On machines with cgroup v2 it takes no place and no processors, runs at the lowest weight and is ended first when memory is short; it then waits again, after three times for a machine with nothing else.
- `queue add --disk light|heavy`, `--repeatable` (a passed run on the same files is not repeated), `--key NAME` (which runs count as the same command).
- The same waiting job added twice by one agent is merged; one with other options replaces the older one.
- Settings in `machine.queue`: `max_pressure`, `max_disk_pressure`, `wait_bound_minutes`, `search_ms`, `best_fit` (off), `keep_minutes` (keeps the room for the same agent's next test; off). Per machine: `max_pressure`, `max_disk_pressure`, `pressure`, `background`, `speed`.
- The Context window panel warns about missing, untrusted (Codex) or silent hooks and says what to run; missing hooks can be added there with **Apply**, after a preview. Upgrade: nothing to do; an install does not merge hook files, so run the shown command when a warning appears. `hook_warnings` silences hooks left out on purpose. `hook-status` now counts equivalent commands and wider matchers as configured.

### Changed

- Job queue: where a machine reports processor pressure (Linux), it limits starts instead of the load average, so programs that wait for a disk no longer close an idle machine. `max_load` still applies elsewhere, and with `"pressure": false`.
- The dashboard does less work per refresh: unchanged telemetry, statistics and query-metrics files are parsed once, the task replay is shared between requests (at most 4 s old), provider session discovery, project name tables and status file places are found once per request, and the size of an agent work folder is measured again only after a time that grows with the cost of measuring it (60 s to 10 min).

### Fixed

- Codex 0.177 names its spawn tool `collaborationspawn_agent`: the hook matchers never matched, so native agents were not checked or registered. The template and the tool names are corrected, and the hooks now see `view_image`. The brief check passes a message that Codex hands over encrypted; it cannot read it.
- Job queue: an agent started by a launcher of the settings that has ended counts by its result, not as a start that was not confirmed; `queue retry` starts no second copy of an agent that runs or ran.
- `session-stats.py record` updates changed transcripts across concurrent sessions and skips unchanged files by size and modification time.
- The context cap hook warns agents started by `agent-run` on their own transcripts once per level. The master keeps its own limits.
- Manual agent follow-ups preserve job-written `report.md` files and save the closing message in `final.md`.
- Semantic document search stays off by default. For projects that switch it on: `helper index` stores vectors under the installed embedding model name and digest, as the search reads them, and rebuilds unversioned vectors on demand.
- The Python package ships the IDE templates, `tools/` and their plugins.
- Stopping a script run no longer fails: two functions had the same name (`end_group`).
- A restarted task loop no longer posts a "Start" line a second time for the same tasks.
- Guards: text that a command only stores or searches for (quoted here-documents, search patterns) and plain reads are no longer refused; a command queued with `queue add --` is checked as if run.
- `benchmark/live_ab.py`: a run that times out or returns no readable result counts as a failed run of its arm; its missing usage is left out of the token, cost and time means (PR #1).
- The write gate and the Codex patch hook refuse a call when they cannot load, and name the install command that repairs them; an install from a checkout repairs a broken kit folder.

## 15.6.0 - 2026-12-26

### Added

- Keywords line of documents: the rules, brief, handover and starter templates ask for `Keywords: a, b, c` in every `.md` and `.txt` file below `docs/`. `doc-search.py keywords [--check] [--changed]` lists those without a good line as `path:line: warning: text`; the task loop keeps one task per project and reminds the master once a day until none is left; after a new document without the line the after-tool hook says so once. Setting `doc_keywords`. Editor tasks for VS Code in `templates/ide/`.
- Start queue for agent jobs: `queue agent JOB BRIEF --task N --when LIST` hands a job in, and the queue service starts it once its conditions hold and load, memory, disk, number of agents and quota allow it. `queue next` reminds the master once; `queue status --agents` says why each one waits; `queue move`, `hold` and `release` change order and holds. Off until `machine.agents.enabled` is set.
- The panel Machines and queue lists waiting agent jobs and reminders under Next agents, with buttons for order, hold and removal. The word "stop" in the user's message to the master holds the waiting agent jobs.
- `agent-run --check`: only the checks before a start (exit 0, 2 refused, 4 no quota now).
- `batch fit [PATCH...]`: whether finished patches fit the project and each other (conflicts, join order, patches made on top of others, removed or renamed names that another patch uses); the task loop runs it when a listed patch file changed.
- `query "SELECT ..."`: read-only SQL on a copy of the records, with promised views, `--json`, `--csv`, `--views` and limits on time, rows and size. Paths are shortened, keys and e-mail addresses masked.
- `doc-search.py vectors export PROJECT FILE` and `vectors import FILE`: the cached embeddings of one project move to another computer in one checked file; a project set `private` is refused.
- `q-topic --merge OLD NEW [--project NAME]` moves a project's questions to an existing topic in one ledger write, and automatic decision exports follow. `q-add --new-topic` warns when a similar topic exists.
- `handover-refresh --add-block` keeps a short summary of agents, questions, blocked or paused tasks and services in the handover, refreshed at claim, turn end and before compaction.
- The brief template lists the kinds of fault that reviews find most often, for jobs that write code.
- `code-search.py def|callers|refs|uses` take several names; the output is grouped by name.
- `code-search.py uses NAME` lists the places that use a field or constant, with the method around each.
- After a broad grep for a class or method of the code index, the after-tool hook names the matching index command: at most once per name and three times per session, and not for plain text, logs or documents.
- `code-search.py --project KEY` also works with `SESSION_MASTER_SEARCH_COPY`.
- After an edit of a `.py` or `.json` file, `post-hook` and `context-cap-hook.py` parse it and report a syntax error, else nothing (not for JSON with comments). Only files of the project, of a registered project or of the agent's own work folder and copy are read, at most 1 MiB per call (skipped files are named). The Claude and Codex hook templates run `post-hook` after edits; upgrade: merge that entry, or nothing to do where `context-cap-hook.py` is installed. The installer adds no hook that a group without a matcher or with a broader one already runs.

### Changed

- Fewer file checks: `t-list`, `status-all` and the dashboard list each status folder once.
- Size warnings for the handover name the longest paragraphs.
- Clean-up of finished agents' folders is faster: kept folders are no longer read through, `sweep-work --dry-run` prints each folder as it is decided, and one round of the task loop removes at most `work_sweep.per_round` (25) folders.
- `code-search.py refs` prints `file:line` and the enclosing method; `--source` (`-s`) adds the source line.
- The first search on a working copy takes over the whole index file of the project (also while it is being written) and reads only what differs.
- The dashboard server keeps up to 128 connections waiting (was 5).
- The kit's git calls, the agents' launcher included, pass `-c core.fsmonitor=false -c safe.bareRepository=explicit`: no monitor program named by a repository runs, and a bare repository is not picked up from the current folder.

### Fixed

- A message that a running agent did not read before its run ended starts one follow-up run, or the master is told that it was NOT delivered.
- A follow-up run started for messages no longer empties or replaces the job's `report.md`; its closing message is in `final.md`.
- Imported questions without a project line show their topics in question views and decision lists.
- Job queue: a job that only held room for work run elsewhere was shown as cancelled with exit code 130 when that work ended. `queue finish ID CODE` ends it as done or failed with the work's exit code.
- Dashboard: a save that fails because the writer is busy, the connection is lost or the server answers 502, 504 or 503 (not `unavailable`) is sent again after 1 s and 3 s, then offers "Try again". One request id per save makes the server write it once, also after a restart. A resend older than the kept records is refused. A task action that meets a busy ledger answers `503 busy` after 5 s instead of running into its time limit.
- A working copy is searched with the project whose files it holds. A copy that matches no project is refused with the reason, instead of an empty answer.
- `callers` lists method references (`X::name`, Java and Kotlin); `X::new` counts as `new X`.
- `def` gives the line of a Java declaration, not of its annotation.
- `hier` lists the classes that extend or implement a class from a library.

## 15.5.1 - 2026-12-26

### Fixed

- Job queue: a session, dashboard or service with an own state folder used another queue than the rest, so `queue status` and the dashboard could show an empty queue while jobs ran, and two services watched the same machines. There is one queue per user; only a state folder in a temporary or agent work folder has its own. `queue stop` and a starting service end the 15.5.0 service of another queue folder, and the service takes its waiting jobs over once. A job still running there is left to end and is not followed; `queue status` and the service log name such a folder.
- Job queue: two entries of `machine.runners` with the same work folder (the default of `local` ones) no longer end each other's jobs, and may receive the same file at the same time.
- Job queue: a job added by a started agent keeps the agent's marks, so `master.py` refuses the commands of the master in it, as in the agent itself.
- Job queue: a queued job no longer gets an agent's marks, or the variables that let the dashboard's server write, from the machine's settings, its login or the queue service.
- Dashboard panel "Machines and queue": load and its limit, memory and disk show two decimals, the same numbers inside the reasons why a job waits.
- Dashboard and `session-stats.py agent-tokens`: an agent run as its own program (`claude -p`) shows its context, times, requests and tokens; its session is no longer taken for the master's context.
- The session id of a master with a thread of its own is never counted as an agent.
- An added project's `hard_rules_areas` is no longer reported as ignored; `scaffold` follows it only with the project's own `hard_rules`, as agents do.
- A heartbeat file no longer stays behind when its refresh thread cannot start.

### Upgrade notes

- Restart a running queue service (`master.py queue stop`, then `queue start`) and the dashboard.
- Empty the job queue (`queue status`) before going back to 15.5.1: that version does not know the agent jobs and reminders of the queue.

## 15.5.0 - 2026-12-26

### Removed

- Support for the program `gemini-cli` (command `gemini`): the Gemini program is Antigravity CLI `agy`. Gone: its hook templates, `context-tune --apply-gemini`, the setting `main_context.auto_compact.gemini_settings`, the variables `GEMINI_SESSION_ID` and `GEMINI_CLI_TRANSCRIPTS_DIR`, and the reading of its session files (token statistics already recorded stay).
- Upgrade: nothing to do. The name `gemini-cli` in a saved setting or in `--provider` is read as `antigravity`. An existing `.gemini/settings.json` and `.gemini/skills/` are left as they are; the handover skill for Antigravity is now `.agents/skills/handover-session-master/SKILL.md`, and `helper ask` with the backend `gemini` runs `agy`.

### Added

- Job queue for several machines: `queue add` puts a command into a queue shared by all projects, a service runs it on the first of the machines of `machine.runners` (local or over ssh) that may run it and has room, with `GET /api/v2/queue` for the dashboard. See INSTRUCTIONS.md, Job queue for several machines.
- Hard rules can be split into a short core and one file per design area (`hard_rules_areas`): agents get the core and the areas of their job; `master.py rules --area`, `agent-run --rules`. One file works as before.
- Reuse of topics: `q-add --topic`, `q-topic` and `t-topic` refuse a label the project does not have and list its topics; `--new-topic` creates one. Case and spaces are ignored. The topic fields of the page offer the project's topics, the hint for a question without a topic names them, and the Topic selector changes its options one by one.
- Messages to a running agent: `agent-tell JOB TEXT` (delivered by a hook for Claude Code, by a mailbox the agent reads with `agent-mail` for Codex and Gemini). See INSTRUCTIONS.md, Messages during a run.
- `listen`: `inbox-wait` that also reports the STATUS line or silent end of each agent.
- Provider fields and methods for message delivery and waking the master.
- `agent-run --context-limit N|research|max` and `--model-reason TEXT`; setting `agent_kind_efforts`.
- Provider fields and methods of a launch: ground rule lines, default runtime, settings of a job in another project folder, recovery of an earlier launcher's files, quota refusal.
- Claude jobs of an added project get the home's hooks and permissions and the project's rules files.
- Listener: agent ends and READY lines of status files are collected for 180 s and printed with the unread posts; silent agents are noticed once; out-of-date task-loop posts are dropped; one listener at a time, asked for by the Stop hook when missing; `agent-run --detach`; settings block `listener`.
- Prompt hook lines repeat only for a change that matters: not for a new load figure, the order of providers or the search index of another project; the inbox line when the senders or an urgent post change.
- A provider names the lifetime of its prompt cache (`cache_lifetime_minutes`); for Claude Code it is read from the latest cache write of the session (5 or 60 minutes).
- Starter files for `docs/` and `tools/`: the install adds the missing ones to the project; `master.py scaffold [--project KEY] [--dry-run]` does the same for the home or a registered project. An existing file, folder or link is never changed. `claim` names a project without `docs/`, `tools/` or its rules file.
- The install records a checksum and a copy of every kit file. `master.py kit-check` names changed, missing and added files, the session start and `claim` report them in one line, and `master.py kit-restore PATH ... | --all` puts originals back after saving the changed file.
- An upgrade saves a changed kit file before it replaces it and names it.
- General tools in `session-master-kit/tools/`: `cmd-log.py` with the plugin `plugins/cmd_log.py` (log of shell commands and permission prompts), `move-files.py` (move files and correct the references, with undo), `dedupe.py` (identical files become APFS clones; settings `dedupe.folders`, `dedupe.skip`), `keep-awake.py`, `ci-logs.py` (GitHub Actions runs, logs and waiting; setting `ci_repo`). Python standard library only.
- `t-pause` and `t-resume` take several task numbers (`1,2` or `1 T2`). `t-pause` refuses a further number without a comma or `T` (`t-pause 1 2`, `t-pause 1 2 days`) and pauses nothing, as it could be the reason: quote the reason (`t-pause 1 "2 days"`).
- Dashboard panel "Machines and queue": one card per machine with pause and resume; running, waiting and finished jobs with their log, cancel, to the front and run again.
- Speed log of the dashboard: per panel the time to compute and to wait, the answer size and failures; from the page the first data, all panels, each refresh, time-outs, age of the data and page errors (kind and place only); once a minute the load of the server and the task loop. Numbers and fixed names only, in `perf/` of the state folder, one file a day, at most 2 MB a day, 14 days. Setting `dashboard.perf_log` (default on).
- `master.py perf [--days N] [--json]`: median, 95th percentile, longest and time-outs per panel, the page's load and refresh, server load, by day and by kit version.
- A post to the master when the refresh stays slow for 10 minutes or time-outs repeat (at most one in 6 hours, one more when it is good again). Setting `dashboard.perf_warn_seconds` (default 5, 0 = off).
- Panel **Speed**, shown after it is chosen in the Panels menu.
- Setting `general_settings.ollama_embed_keep_alive` (default `30s`): how long the model server keeps the embedding model loaded after a request.

### Changed

- Dashboard panels work on demand: the page asks only for the panels on the screen and the small data of the top strip, a panel scrolled into view loads at once and a background tab asks for nothing. The server computes only what the panels of a request need (`providers:strip` is the light provider read), so a single panel no longer builds every statistic and project view.
- The safety checks (git and write protection) refuse the call when the check itself fails: a time-out, a killed or missing program, no Python 3.12. The Claude templates set `"onFailure": "block"` (Claude Code 2.1.295 or later) and the Cursor template `"failClosed": true`; `setup` and the next claim add the keys to existing hook settings. All other hooks let calls through as before. Way out when the kit is broken: INSTRUCTIONS.md, "When a safety check cannot run".
- An agent can run only the `master.py` commands it needs (reading records, `post`, file locks, `brief`, waiting, copies, shared machines); the commands that change the records or the master lock are refused to it; of `queue`, `start`, `stop`, `serve`, `pause`, `resume` and `first` are the master's.
- A refused git command names the reason.
- A post of a running registered agent that starts with `QUESTION:` or `BLOCKED:` is urgent: it wakes `inbox-wait`, `listen` and a queued Codex master at once.
- `agent-run` without `--limit`: Claude Code and Codex jobs have no runtime limit, Gemini jobs 180 minutes, others 60 (before: 60).
- `agent-run` refuses a top or deep model without a reason and a context limit.
- `agent-run` adds the lines about messages to the agent's rules; Claude agents get a `--settings` file with the delivery hooks.
- The cold cache warning starts after the cache lifetime of the provider instead of a fixed 10 minutes; `idle_cold_cache.idle_minutes`, when set, still wins (the starter configuration no longer sets it). Upgrade: a configuration written by an earlier starter still holds `"idle_minutes": 10` under `idle_cold_cache`; remove that line to get the lifetime of the provider.
- Gemini prices follow the price page of 2026-12-25, with its dated changes of 2027-01-01 (3.8 and 3.6 Flash) and 2027-01-12 (Gemini 4 cache writes at 1.25 times the input price).
- The closing message of an agent is written to `final.md` in its work folder, and to `report.md` only when the job wrote none itself.
- Questions are embedded in one batch, and background indexing runs only while a dashboard page is open and shown; a manual rebuild runs at once.

### Fixed

- A handover is no verdict about a model. `agent-done` of a handed-off job no longer records `partial`, older rows of that kind are not counted by `models`, and model notes that rested on them close. `--result partial` given by hand counts.
- Dashboard: the notice "Refresh timed out" is shown only after a refresh timed out.
- An inbox whose read position is past its last post (the file was overwritten or cut) no longer counts posts as read: all of them are unread again, one post says so, and post numbers go on above the old ones.
- Tests: each script that imports `tests/kit.py` uses its own home and state folders, whatever its name.
- The question reminder of the Stop hook lets greetings and open offers of help pass ("How can I help you today?").
- `status`, `who` and the Processes panel list open Antigravity window chats and terminal agy chats with their sub-agents (`status-all` too); they are read only when asked.
- The server process of the Antigravity window (`agy --hub`) is never elected master.
- Dashboard: long question conversations with pictures scroll in one place: the message box stands below the conversation and covers no message or button, pictures have no scroll box of their own, and a sent message is in view.
- Dashboard: the conversation of an open question loads as fast as that of an answered one, also right after a write to the ledger: it reads the records of the items which concern the question instead of replaying the whole ledger.
- Dashboard: statistics panels that take more than 1 second of CPU time to compute are answered from the last result, with the current live data, while one background computation makes the next; computations are spaced by 15 times their CPU time. A write from the page still gives a new computation at once.
- The git settings are also protected from a sub-agent's command that reaches them through a variable it sets itself: a pattern, an index, a redirect, or removing the folder that holds them.
- Commands that only read (with plain variables or patterns) and a test file of the kit that is run by name are no longer refused as a change of the git setting.
- Without the SMK server the patch check of Codex runs in the caller's process, like the other guards.
- `inbox-wait` and `listen` no longer report a session or an agent as ended when its process cannot be verified (restricted terminal).
- `inbox` names a line without a time stamp and goes on.
- `smk setup` with the host `antigravity` enables the Gemini provider in a new installation; existing settings stay.
- The Antigravity self-compaction note states what `agy -p "/compact"` can do.
- The task loop reads large sources without holding the master guard and the ledger lock; a command that waits for a lock waits longer, and the time-out message names the command of the holder.
- The test suite drops inherited variables that name state, record and transcript folders.

## 15.4.0 - 2026-12-25

### Added

- `t-add --question N` links a task to a question and copies its topic; a task text that names exactly one question of the same project is linked the same way. `t-topic N "LABEL"` sets the topic of a task. Tasks show their topic, the filter finds it, and a topic change of a question reaches its linked tasks.
- A topic selector beside the project selector of the **Questions** panel, saved with the view.
- A finished question closes by itself after `questions.close_after_days` days (default 7, 0 = off).
- UI tests of the dashboard decisions.
- Collected wake-ups of the master (`task_loop.wake_batch_seconds`, default 300, 0 = off): ended agents and inbox posts share one window, opened by whichever comes first; at its end `inbox-wait` delivers all unread posts and the held agent launchers of the master exit (records are written at the real end). Author posts, STOP, live service failures, allowance or disk alarms and failed agents do not wait.
- `agent-run --then JOB BRIEF_FILE KIND` (at most 4 jobs): the launcher starts the next job when the one before ended with `STATUS: DONE`, after checking master lock, no post with the word `stop` (any case), provider, allowance and disk again. A job ends well only when its report holds the line `QUESTIONS: none` and no other question line (agent briefs of the kit ask for it); a check that fails or cannot run ends the chain, and the master wakes once at the end of the chain. Only the master session starts a chain; a stop signal ends it.
- `agent-run --group NAME`: the jobs of a group wake the master once, when the last one ends, or at once when one fails (the same rule as in a chain).
- Task-loop posts that repeat the state of one task are shown as one line, and none is posted for a task whose agent was just started or ended.
- Wake-ups of the master per hour, and those that brought nothing, are counted in `wake-hours.json` of the state folder.
- `master.py q-topic` lists every topic used and sets the topic of a question.
- `master.py proc-wait` takes `--file F --match REGEX` and `--timeout SECONDS`: one wait inside a command, which prints one line and ends with 0 when a PID ends or a line of the file matches, else with 3 after the time limit (default 540 s). The agent ground rules name it and ask for long output in a log file.
- Claude agents started by the kit cut command output at 10,000 characters (`BASH_MAX_OUTPUT_LENGTH`, unless already set); a longer result shows only its first 2 KB, and the full output of a successful command stays in a file of the session.
- `git_write_repos` (default empty): further repositories in which the claimed master may run single direct `git -C REPO add`, `commit -m`/`-F` (also `-q`) and `push origin HEAD:refs/heads/main` (or `push origin main`) calls while home has `"git": "commit"`. The repository's own config may hold only harmless keys and no hooks. Everything else stays refused; sub-agents cannot edit the settings files that hold the list.
- Script buttons of questions: the master attaches them with `--action 'LABEL' SCRIPT [ARGS]` on `q-add` and `q-write`, or with `q-action`. The question dialog shows them in the row **Runs a script** with a Stop button. One run at a time; at its end one inbox post from `script-button` and one line in the question's chat.

- Review findings in the ledger with a verdict: `master.py finding add|verdict|list`; `batch fault --file` and `batch drop`; the maintenance health part names closed reviews with findings that have no verdict.
- Joint reviews cover at most `batch.review_group` (4) changes, one review order per group with the strict text of `templates/review-strict.md`; `batch review N --done` records the faults planted and caught per change, and `batch passed` needs them for every change.
- The pre-compaction guard also checks that the handover names every running agent and task in progress (`precompact_guard.check_note`).

### Changed

- One button **Send** in the question dialog for every message.
- An answer or a reply never closes a question; **Close question** is offered on every open one, and an answered question waits for the master. It stays in the open list, not the closed one, until it is closed.
- The **Continuous** flag is gone from the dashboard; older ledgers read as before.
- `q-done` is refused while the author wrote last and the message is neither handled (`q-handled`) nor replied to.
- A plain read of a script named in `master_only_commands` (also of an added project) is no longer refused; running it stays refused, as is a read that writes a file.
- `cut` counts as a plain read.
- The **Questions** panel is one list without topic groups, sorted by status (Answered, Answer, unread, read, waiting for the master, closed), newest status change first. Search results keep their order.
- A question you never wrote in shows **Answer**, not a green **Answered**.
- A question keeps its "reply is there" mark when the master writes a second message after a reply.
- A topic cannot hold control characters.
- Every answered or closed question has a write box, whoever started it. After a follow-up on a question of the master it goes on as a conversation: the master replies with `q-write`, and **Close question** shows again.
- The **Compactions** window has one table of all compactions, newest first, with a **Trigger** column and the count of each trigger in the headline; nothing is cut at 200, and `GET /compactions` without `limit` returns every entry.
- After a follow-up on a reviewed approval, a new question of the master without new pictures is a plain one with its choices, not an approval.
- Follow-ups on a question of the master are not exported as decisions.
- An archived question shows no write box.
- A question shows one label: a yellow **Waiting for master** while the master has the turn, or closed the question without a reply and without a handling record for your answer. The badge **not handled yet** is gone.
- The question dialog shows the current exchange and the 4 before it, opens at its end, and keeps the place on a refresh and on **Show earlier messages**.
- The "Review active tasks" reminder leaves blocked tasks out.
- The reminder for a task without owner, update or block repeats with doubling pauses, up to 8 hours; a change of its progress state, of its progress update time or of its ledger status brings the first pause back, other changes of the task do not.
- A `Start T...` post names only the tasks that are due: each task at most once per repeat time, also when the line was away in between. A `Start T...: dependencies closed.` reminder counts as that post.
- `t-list` computes the token summary once.
- The refusal of an unclear shell command that names a settings file says that it is not a plain read.
- A shell command that names a settings file of the kit is refused when a word may turn into an option or into more than one word (also the zsh forms `$=x`, `$~x`, `$^x` and a quoted `"$@"`), when `python3 -m json.tool` gets a variable or pattern, and when it runs `code-search.py`, `doc-search.py`, `master.py` or `py_compile` on anything but the files of the installed kit. In such a command a kit script must be written as a plain path without links, a folder change must have one literal folder without `..` (and `popd` makes the folder unknown), `python3 -m json.tool` and `-m py_compile` need `-I` (`json.tool` at most one file name), a `printf` with anything but literal numbers behind its first word needs a literal format whose only conversions are `%s`, `%b`, `%q` and `%%`, an unquoted `$~name` is refused, an unquoted pattern in a `printf` is refused, a parameter with an index is refused also inside double quotes and here-documents, and a variable is the folder of git `-C` only before the subcommand. The same holds for `py_compile` in a command of an agent that names a module of the git setting or of commits: it needs `-I` and files of the installed kit.
- After a `cd`, `pushd` or `popd` whose folder cannot be told (not one plain folder), a relative path counts as naming a settings file of the kit when it ends like that file. `..` behind a link is also followed as the shell takes it.
- A command of the master that an assignment or `read <<<` keeps inside `$(...)`, backquotes or a glob qualifier counts as run.
- `printf` with an option from a variable, or with a numeric format over a computed argument, does not count as a command that only prints text.
- README links the technical report on arXiv first after the version; the smoke test checks that link.
- A server no longer takes over the record or hook config of another project's running server and restores its own when lost, then taking in the waiting folder at once without running a request twice; `server --stop` ends only the recorded dashboard (`--all` for every one).
- An agent process is never elected master.
- Token records: the copy of the parent's records at the start of a forked Codex rollout is not counted again. Rows already recorded from such rollouts change only when the rollout still exists and is recorded again.
- Token records: the transcripts of Claude Code workflow agents are recorded.
- `report --by` names the reason when a table cannot be shown, and a spend report by task or task category says what its amounts count.

### Fixed

- A question the master replied to no longer shows as waiting after it closes; `q-show` of a master question closed by `q-done` ends with `Closed: REASON`.
- `q-reply`, `q-write`, `q-reopen`, `q-handled`, `q-done` and `q-edit --text` no longer pass over an author message the session was not shown, also one saved between the command's read and its write: they print it and exit 1. `ack N` no longer moves the inbox cursor above N.
- A ledger write on a database that stays locked past the busy timeout ends with one line and exit code 1 instead of a traceback, and the revision line it had appended is removed, so the command can be repeated without saving the change twice. A locked database is no longer taken for a missing or damaged one and rebuilt.
- The token heat map labels its days with the one date format, and the dynamic notices of the Task Loop are marked as special conditions.
- Antigravity CLI (`agy`) comes first in the README and instructions, with its install command; the Gemini CLI settings are marked as for older installs. The one-shot sub-agent command is `agy -p`, or `gemini -p` where only the Gemini CLI is installed (was always `gemini -p`). Setup also finds `agy` in `~/.gemini/bin`, and no longer takes `~/.gemini` alone as a Gemini CLI on a machine with Antigravity.
- Antigravity: a native sub-agent (`conversationId` other than `rootConversationId`) is treated as an agent, not as the master: the agent guards apply to it, it gets no `MASTER INBOX`, reply reminders, watchdog lines or handovers at its start, and its `Stop` asks for nothing and leaves the master's stop chain alone. A payload without `rootConversationId` is read as before.
- Antigravity: native sub-agents are listed with id, role, model and state (the transcripts carry no `cwd`; the launch result names the project), and a launch whose brief names a status file is registered with its id and model.
- Antigravity: the compaction count and history come from the `CHECKPOINT` rows of the transcript (sizes approximate).
- The Antigravity hook template has the `Stop` entry; an install or upgrade adds it to an existing `.agents/hooks.json`, a `Stop` entry of the user stays.
- `context-tune --apply-gemini` and its texts say Gemini CLI only; inside an Antigravity session it writes only with `--settings FILE`.
- `master.py claim` in a terminal that does not permit `ps` names that cause, also in a sandbox that refuses to probe a process.
- The process of a started agent (`SMK_AGENT_JOB`) gets no `MASTER INBOX` from the context hook, unless the master lock names its session.
- Antigravity: the message of an agent's first run and of a follow-up names the status file and its closing line; a follow-up that only asks a question could run three extra calls and end unfinished.
- **Tasks** panel: a title does not share its row with the tags.
- Server record: who writes it follows the owner file of the state folder, not the `state_dir` setting. A server that answers keeps its record except against the owner's server; another project's server leaves a missing, dead or silent record of an owned folder alone.
- **Agent results** shows short numbers without a trailing `.0` (`35k`).
- The "Refresh timed out" notice has a close button.

### Upgrade notes

- Going back to 15.3.0: the `finding` commands are not there, and findings and batch counts are ignored but kept (an upgrade shows them again). The Antigravity `Stop` entry stays in `.agents/hooks.json`, and the 15.3.0 stop hook treats the stop of a sub-agent as the master's: remove the entry there if sub-agents run. One notice that a list file was edited by hand can appear.

## 15.3.0 - 2026-12-24

### Added

- At the end of a foreground agent job a one-line warning names the existing test files from which a patch of the run (`*.patch` in its work folder) takes assert lines or test cases, or which it deletes, when no brief of the job names the file. Lines the patch adds again, also in another test file, are not counted. `agent-run` keeps the brief of every run in `brief-runs.md` of the work folder. The warning blocks nothing.
- Server guard: `server` and `dashboard` run the SMK server as the child of a small guard process. After a crash (exit code other than 0, or a signal) it is started again on the same port, at most 3 times in a row; then the guard stops, writes the reason into the start log and posts it to the master. A run of 10 minutes resets the count. `--stop`, a restart and an update are no crash; `--foreground` runs without the guard. A restart or update keeps the old server until the new one is ready. A server that restarts itself after an update from an earlier version gets a guard; its niceness stays until it is stopped and started again.
- Server priority: high priority class on Windows; on macOS and Linux the server runs at niceness 0 also when the caller is niced, where `launchctl` or `systemd-run --user` can start it (otherwise the start says which niceness it has).
- `master.py batch`: a batch list per project for finished changes (`batch add`), a waiting time (`batch.quiet_minutes`, `batch.max_minutes`), `batch start --now`, `batch delay`; `inbox-wait` and the task loop name a started batch; `t-list` shows the joint review state of a task.
- `batch run` joins the changes of a batch on one fresh copy and runs each test command once; a change that does not fit is named with file and line, a change that alone makes a test fail is set aside into the next batch, and a batch over `batch.max_lines` (2000) is split by files.
- `batch review` (setting `batch.review`), `batch fault`, `batch repair` and `batch fixed` keep one fault list for one repair agent; a change still faulty after its second repair is taken out.
- `batch passed` and `batch install` install exactly the files that passed; after any later change the batch counts as untested and `batch run N --again` joins it on the present project.
- `batch add` tries the merge at once and starts `batch check`, which breaks the changed lines one at a time and lists the breaks no test notices (`batch.auto_check`, `batch.check_test`, `batch.check_minutes`).
- `merge-patches --dry-run`.
- **Tasks** panel and task window: a tag for tasks of a joint review (waiting with the planned start, running, repair, passed) that lists the tasks of its batch, and a switch **Joined review only**.
- Dashboard: project, provider and loaded time ranges are filtered in the page without a request (`projects=all`, `usage:<range>:*` on `GET /panels`).
- Dashboard: every table sorts by its column headers, in the page only, with one shared piece of code; the choice is kept per table in the browser.
- Dashboard: the question window opens at once with a loading message, and offers **Retry** when the conversation cannot be read.
- Dashboard: the name of a running worker on a task row opens its messages and recent output.
- **Tasks** panel: a message says when a part of the task list could not be built; the fault is logged once (`incomplete` in the panel data).
- Longer ranges of the token heat map name the total of each day.
- **SQLite** panel: a **Project** column, plain names (Code search, Docs search, Embeddings, Ledger) with the relative path as tooltip, the ledger database, and a **Leftover** mark for a database that the kit does not use outside the `.smk/db/` folders.

### Changed

- `status-all` replays the task ledger once for its two reads of the tasks (again when the ledger changed between them), and the question threads ask for the registered projects once instead of once per event.
- A provider rated `very_low` is named after all others for general work; helper backends keep their order.
- The provider self-test opens or reopens an improvement note only after two bad readings at least five minutes apart.
- A Stop hook call that the server does not answer is not kept in the waiting folder.
- A running server takes in waiting `agent-hook` and `event-hook` calls once a minute instead of only at its next start.
- Self-compaction is on by default: with no saved `self_compaction` value the switch "Self-compaction" (dashboard, Context window panel) reads as on, for new installs and upgrades. A saved `false` stays off, a saved value that is no boolean counts as off, as does a `general-settings.json` that cannot be read, and a provider that cannot compact its session stays off with its reason. Claude Code now counts as unable without the kit's mod (`plugin.json`, `hooks/hooks.json`, `hooks/register.ts`) in `.claude/skills/compact-on-request/`: the master is then asked for `/compact`.
  - Upgrade: an installation that never set the switch had it off and now has it on. The master session is then told at 75 % of its hard limit and at the limit to save the handover and end an answer with `[[compact now]]`, in place of being asked for `/compact` or a new session.
  - To switch it off: untick "Self-compaction", or set `general_settings.self_compaction` to `false` in `session-master-config.json` (a value saved in the dashboard wins).
- Dashboard: a project that is registered, renamed or removed while the page is open shows in every project selector without a reload; a chosen filter and an open form keep their values.
- **Questions** panel: only unread replies stand above the topics; **Answered** is green until read, then blue; opening a question marks it as read; a new question starts as **Master decides**.
- **Tasks** panel: one **Blocked by** label names the open dependencies.
- **Projects** panel: the saved setting shows at once (the write returns the new rows), and a click with an old settings-file stamp is sent again when the project's own values did not change.
- Token charts write "500k" in cells and tooltips; empty token tables show **No data.**; test durations are right-aligned.
- Dashboard API: every answer is encoded once, by the C encoder. Version tags (`ETag`, panel versions) are taken from the sent bytes, so they differ from earlier ones once. `GET /meta` and `GET /panels` add `projects_version`; SQLite entries add `label`, `rel_path` and `leftover`.
- Dashboard server: an open page costs less CPU. The usage per task is computed again only when one of its inputs changes, unchanged brief and status file heads, picture paths, price keys and archive month lists are reused, the collector runs less often, and recording statistics leaves an unchanged `session-stats.jsonl` as it is.

### Fixed

- The master's Stop hook uses the lines of the task loop's last round while nothing they were built from has changed, instead of observing all tasks again within its time limit.
- Judged runs filed under a provider that does not serve their model count neither for `brief` nor for the model notes.
- `context-tune --apply-claude` does not replace a read-only settings file when it sets the output style or switches off built-in MCP servers.
- An agent start is tried again after a short random wait when a lock times out or the ledger database is locked or busy (4 tries; not inside hooks).
- `merge-patches` takes `diff -ruN` patches (command lines, two different top folders, epoch dates and `@@ -0,0` for new and deleted files) and merges files of `copies.keep_both` that two patches change.
- Dashboard: the **Limits** dialog of a provider, reopened right after **Save**, shows the saved values (before: the old ones, such as a cache lifetime of **(no choice)**, until the panel was read again).
- Dashboard: the task groups of the daily and weekly windows add up to the window totals; task charges without a usage record count only up to the measured usage.
- Dashboard: a project registered or removed while the server runs is known to filtered statistics without a restart.
- A wheel install contains `hook.cmd` and `smk-server.bat`.
- A first install that fails leaves no `.smk/` folder in the project.
- The first write into a state folder that does not exist yet runs; before, the server could not start and the write was left queued.
- A follow-up of an agent job uses the current index folder of its project (below `.smk/db/`), not the one stored at the first run.
- An upgrade from a release before 15.0.0 moves every unchanged file that left the kit; several released versions were taken for changed files and stayed.

### Removed

- Live Docs usefulness: the hint after a hybrid search, `doc-search.py useful`, the block in the **SQLite** panel and the `docs_usefulness` field. An existing `docs-usefulness.json` in the state folder is ignored.

## 15.2.0 - 2026-12-23

### Added

- Self-compaction: a switch in the dashboard's Context window panel (default off), a Claude Code mod that the installer puts in `.claude/skills/compact-on-request/` (an answer ending with `[[compact now]]` compacts the session and sends one prompt to go on), one hint to the master at 75 % of its hard context limit (not below 100,000 tokens), a hard-limit reminder that names the marker, and `master.py self-compaction`. Codex (Stop hook, app server), OpenCode (plugin) and Copilot CLI (extension) have it too, with `master.py self-compact`, one nudge after it and the reason when a session cannot be compacted.
- Disk guard: with `disk_stop_gb` (GB, per project) commands that write much and agent starts are refused while less space is free on the project's disk; reading, deleting, file tools and the other `master.py` commands stay possible. Without the setting nothing changes.
- `"git": "commit"` (home or `projects.KEY`) and `master.py git-commit`: the claimed master commits the named files and pushes the branch, after checks of branch, staged changes, file size, login file names and added secrets, and the optional `git_check` command; staged and committed contents are compared with what was checked before the push. Direct git writes stay blocked. A wrong `git` value of an added project is reported and counts as read-only instead of stopping the kit.
- Dashboard panel **Projects**: every configured project with its folder, the date of its last git commit and a checkbox "SMK commits and pushes here" that sets the project's `git` value to `commit` or `read-only` in the settings file.
- Workflow runs of Claude Code in the master session: `status-all`, `procs` and the dashboard show each run's agents (label, phase, model, effort, tokens, state) under its task, `master.py workflow [RUN N]` names a run's task, the tokens of an ended run are booked on the task once, and the task of a live run gets no missing-owner, agents-done or stalled reminder.
- The master's task loop records session totals, compactions, restarts, setting changes, daily refused commands and daily savings in the ledger, secrets masked (messages are not recorded); the new command `state-rebuild` writes the state folder files back from them.
- Prompt cache lifetime: the provider limits dialog and `context-tune` show per provider and role the value in use, the recommended one with the used lifetimes and the cost of 5 to 60 minute pauses, and how to set it. Claude: 5 minutes or 1 hour for the master (`promptCacheTtl`) and the sub-agents (`subagentPromptCacheTtl`), written on Apply or Save; `context-tune --apply-host` writes the chosen values.
- Prices: Claude Opus 5.6, Sonnet 5.6, Mythos 5, 5.1 and 5.2; per request fast mode, US-only inference, Batch API and Claude Haiku 5.5 prompts over 100,000 tokens. `master.py stats backfill` recounts stored rows from the transcripts.

### Changed

- The code and document indexes of every project lie in `.smk/db/` of that project's repository, the embedding cache and the ledger database in `.smk/db/` of the coordination home. A `db` or `embed_db` setting, `SESSION_MASTER_RAG_DIR` and `CODE_SEARCH_DB` still win; a `.smk/db/` that cannot be made or written keeps the earlier place in the state folder. Indexes and caches are built again when absent. The ledger database, which also holds the file claims, is copied once from `ledger-store/` of the state folder; that file stays.
- Sub-agents of a home with registered projects no longer get `SESSION_MASTER_RAG_DIR` unless the user set it, so they open the same databases as the master.
- Temporary files of the kit lie in `.smk/tmp/`, the system temporary folder only when that cannot be used. Each agent process gets `TMPDIR`, `TMP` and `TEMP` = `.smk/tmp/<job>/`, with a short name of at most 8 characters when a Unix socket path would not fit; a very long project path can still exceed the limit. Helper AI CLIs still run outside every repository. Daily maintenance removes files there after 14 days (before: 7).
- Agents, helper CLIs, checks, queued and `heavy` commands, merge tests and the test runners start without variables whose names look like keys, tokens or passwords (and URL values with a password); the CLI's own sign-in stays, and `agent_env` / `projects.KEY.agent_env` list further names.
- Guards: `git remote -v` and `git apply --check` count as read-only; writes of `sort -o` and `curl -o` / `--output-dir` and ids of processes passed through a file are seen; folders under another spelling are matched; a native sub-agent is held back while the projects configuration cannot be read or is not valid; a queued hook call that already ran is not run again; more ways of starting `write-allow` are refused; `master_only_commands` patterns may repeat a group name.
- Settings limits: dashboard, command line and configuration take the same checks, and refusals name what is allowed (context limits, quota records and thresholds, estimates up to 365 days, text lengths, intervals, unknown keys); windows over midnight work; task loop settings can be saved field by field. Saved values outside the limits are not used and are named at claim and dashboard start.
- Dashboard: one **Task Loop** panel holds every Task Loop setting and the loop status, replacing the Task Loop dialog, the "Automatically get the next task" box in provider limits and the document consolidation switch in the SQLite panel. Saving sends only the reminder fields changed on that page, so two pages that change different fields of one row are both kept.
- Dashboard: a blue **Answer** or outlined **Read reply** button on question rows; neutral model and token tags; one empty state for **File locks**; a conversation opens at its latest exchange, with the message box pinned on screens from 576 × 760 px; web addresses in messages are links and a `.md` path reads in a browser tab (from registered projects only); a compact **Agent results by model** table; database health first in **SQLite**, which also names registered projects whose folder is missing; tidier headers on phones. `q-write` warns before it reopens a question.
- Compaction history knows the kinds auto, self and manual (else unknown), shown apart in the dashboard and by `context-tune --history`.
- Questions attach only picture files named in their text or given with `--picture`; pictures already recorded from a folder stay. The rules template has the folder layout of `docs/` and `tools/`.
- A first install into a project without a configuration file and earlier records puts the task and question lists and `ledger.jsonl` below `docs/tasks/`. Existing projects stay as they are.
- Watchdog: no leftover post for a process in the tree of a running agent that works in a folder of a finished agent; no "process tree running >45m" post while the agent's log is written.
- Cost estimates: 1-hour cache writes have their own price, also in context tuning; a model priced by a config `pricing` row uses the built-in factor for them; an unknown Claude version number, or a fast request without a listed fast price, has no price, and USD sums name the models without one.
- Shorter texts of the task loop, watchdog, unread-inbox, question review and recurring presets.
- Less CPU: dashboard snapshot, hooks in the server on macOS, repeated commands (status files and milestone times are cached), ledger writes under the lock, and the Python reader of the code index (one pass over the syntax tree).
- A killed server, task loop or index watcher leaves no temporary files behind after daily maintenance, and a restarted task loop does not post the same reminder again.
- Daily maintenance checks the databases of every registered project.
- Tests: server, task loop and index watcher are killed at random moments under writes and checked after each restart (`--seed` or `SMK_KILL_SEED` repeat a run); more cases for history copies, the write guard, `.smk/tmp` clean-up, the guards and the dashboard panels.

### Fixed

- Dashboard: the SQLite panel lists only `.sqlite` files with the SQLite header and no longer walks the work copies in `copies/` of the state folder.
- Dashboard: the Projects panel no longer answers an error when `projects` in the settings file is not an object.
- A save in the dashboard or `context-tune --apply-host` that would change a read-only Claude settings file is refused before anything is written; a saved master limit (dashboard, `context-tune --apply`) stays and names the compaction window it could not write.
- Task loop: the reminders about unassigned agents, closed dependencies and reviews are no longer posted twice when the loop ends between the post and its record.
- Claude Opus 5.6 and Sonnet 5.6 are in the list of known models, so the tier question recommends them and a tier set to one of them counts as usable.
- Gemini CLI, Antigravity, Copilot, Cursor and Devin hook templates run `session-hook` at session start; a Windows hook call from a folder with `%XX` in its name keeps the name.
- Dashboard: the project filter of the Questions and Tasks panels filters the loaded rows at once, without a request (a list could stay empty).
- Search indexes count lines of files with CR-only or mixed line ends as of LF files; a Python file with CR-only line ends no longer fails to index.
- Code search counts form feed, U+2028, U+2029, U+0085 and vertical tab as text, not as a line end, so line numbers match editors.
- Usage charts no longer lose the requests of transcript formats whose parser returns a generator.
- Hook calls served by the server no longer lose their child process under parallel load on macOS: the server keeps its copy of the child's socket until the hook process confirms it has arrived, at most one second, else one new child replaces it; a call takes at most 4.5 seconds.

## 15.1.0 - 2026-12-22

### Added

- `.smk/` in a project's top folder is the one place for temporary files inside its repository: `.smk/tmp/`, made when needed with a `.gitignore` of its own. Agents may write there in their own project, searches, work copies and scans leave it out, and the daily maintenance removes the files of closed jobs and files older than 7 days. The kit writes its own temporary files for project files, installations and merges there instead of beside the file.
- Agents cannot end processes by name or pattern (`pkill`, `killall`, `kill` with ids from `pgrep` or `ps`), in shell commands, here-documents and scripts they write. `end_by_name_check: false` switches the check off.
- `agent-run --root DIR` accepts a copy of an added project below the job's own work folder or in `copies/JOB/` of the state folder, so the brief of `brief JOB --copy` and a copy of `copy JOB` can be started there.

### Changed

- The write guard between registered projects reads a shell command as the shell does: `sh -c`, here-documents, `find -delete`, `xargs`, `sed -i`, `patch`, the source of `mv`, wildcards, variables and links count too. An agent writes in another project only the status file it is registered with; before, it could write every status file and brief of the coordination home. The task and question lists and the ledger copies of every project are written only by the master, whatever `protected_files` of the project names. Git commands of an agent in the home folder of another project are read-only.
- `git_guard` finds the Git calls that the shell makes, also in `$(...)`, backquotes, `sh -c` and behind `xargs`, and no longer refuses a command because a text or a file name in it contains the word `git`.
- With several registered projects, session start adds only the handover of the session's own project. A session of the coordination home also gets one line with name and handover path per added project, instead of every handover.
- Recurring tasks can run every 5 minutes or less often (`task_loop.recurring` `every_hours` from 0.0833, before: 1 hour). The Task Loop dialog, `PATCH /task-loop/nudges` and the config use the same limit; `GET /task-loop/nudges` names it as `min_seconds`.
- Task Loop dialog: another time unit converts the number, scheduled tasks offer minutes and hours only, and an interval that is too short is explained under its field.
- Semantic search is on for Questions and now off for docs when `semantic_docs` is not set, for speed (measured on a real project: 0.36 s per docs search with it, 0.10 s without). A `true` or `false` set in the dashboard or the configuration is kept. With docs off nothing embeds docs in the background, cached vectors stay, and the daily consolidation suggestions pause. `doc-search.py q --hybrid` adds the cached semantic matches to one search, also with the switch off.

## 15.0.0 - 2026-12-22

This release needs Python 3.12 or newer. It runs every write through one SMK server process per project, always keeps the ledger in a SQLite index next to the text file, and removes the root scripts, the search MCP server, the test workers and twelve commands that the dashboard replaces.

### Added

- **SMK server**: the dashboard process also serves `/api/v3`. `master.py` write commands, and plugin commands marked `writes=True`, are forwarded to it and run one at a time as child processes with the caller's identity; a request id makes a retry idempotent. When the server is down the client starts it and retries once, else it queues the write in `server-waiting/` (exit 75); queued writes run before any new request, and failures are reported in one inbox post. `SESSION_MASTER_SERVER=off` runs everything in-process. See [SMK server](INSTRUCTIONS.md#smk-server).
- `kit_cli.py server [--dir PROJECT] [--port N] [--stop | --status]` and the root `smk-server.sh|.bat`: start, stop, or (`--status`) only report the server (exit 0 running, 1 not). Every start writes a start log in `server-start/` (last 20) whose first line is `RESULT ok|failed: WHAT -- TODO`; dashboard `/meta` gains `last_failed_start`. The server stops by itself when its kit folder lost `master.py`.
- Hook launchers `session-master-kit/hook.sh` and `hook.cmd`, one of each for every hook: the hook settings of every host run `sh <kit>/hook.sh NAME` with a host timeout of 8 s. The launcher sends the hook input to the SMK server (`POST /api/v3/hook`) with curl, up to 3 tries with the same request id within about 5 s. The key is read from `<state>/server.curl` (mode 0600), never from the command line.
- `hook_client.py`, the fallback when curl, the server or an answer is missing. It starts the server and tries again; without a server a guard (`hook`, `write-gate`, `agent-brief`) checks the call locally and can still deny it, a record-keeping hook waits in `<state>/server-waiting/` without secret-named variables, and every other hook answers nothing.
- The server runs hooks in a preloaded process that forks one child per call with the caller's environment, folder and parent pid (Windows: one child process per call). A repeat of the same call within 300 s is answered from memory.
- `<state>/hook-errors.log` records every hook that did not go through the server (rotating, 256 KB).
- `q-write N TEXT` replies, reopens or edits the open message, as the question's turn allows. `q-show` prints the last 3 messages (`--full`: all). `inbox-wait [--hours H]` waits for inbox posts while the session is idle.
- `shared-queue.py hold|run|release|status`: one heavy job at a time on a shared machine, locally or over `--host HOST` (ssh, python3), with a visible waiting list, dead-owner cleanup and an optional `--legacy DIR` folder lock. `status-all` prints one line per queue in `shared_queues`.
- Search in a working copy: `SESSION_MASTER_SEARCH_COPY=DIR [SESSION_MASTER_SEARCH_PREFIX=P]` makes `code-search.py` and `doc-search.py` index DIR, reusing the rows of unchanged files from the project's index. `brief JOB --copy` names the search command for the copy.
- `stats daily [--days N] [--peak T]`: fresh tokens per UTC day by job kind and provider, the Opus share and the agents over the peak context. Session-statistics rows of registered agents carry `job` and `job_kind`; `stats backfill` adds them to older rows.
- `STATUS: WAITING <what>` in an agent's status file shows the agent as waiting; it is never reported as stalled. A new status line or estimate note restarts the stall timer.
- `tests/coverage.sh --collect DIR -- COMMAND` keeps the coverage data of one pack run; `--report DIR[,DIR...]` combines them and checks the thresholds without running tests.
- Context limits per role: `provider_rules.<provider>.master_context`, `agent_context` and `research_context` (default `max` = model window - 34000) set one hard limit for the master, sub-agents and deep research, the same for every model. The provider Limits dialog has one row per role with the limit in use, the recommendation, the change in cost per request and an Apply button; `PATCH /settings` accepts `research_context`.
- `context-tune` measures master and sub-agent sessions of each provider separately and recommends one limit for each; it applies nothing by itself. `--apply PROVIDER:master|agent` sets a recommendation, `--apply-host` writes the top-level Claude `autoCompactWindow`, `--history --provider P` filters the history. A role with fewer than 3 sessions gets no recommendation; sessions of unknown role count for neither. Session statistics record the session id of every row.
- `--context-limit N|research|max` for `brief`, `brief-launch` and `agent-add`; required for top and deep models. A value outside the range from the host minimum to the model window is refused with the allowed range. Follow-ups inherit the limit, and `agent-run` passes it to the host (`claude --autocompact`, `codex -c model_auto_compact_token_limit`).
- Dashboard: "N in review" in the needs strip opens the tasks in review as a passing filter, and "N unread in inbox" opens the inbox.

### Changed

- Python 3.12 or newer is required. A kit script started on an older Python runs again with a 3.12+ interpreter (`SESSION_MASTER_PYTHON`, the one recorded by the last install, `py -0p`, `python3.N` on `PATH`); if none is found the command prints one line and exits 1, a hook prints `hook skipped`. `install` and `platform-check` print `python:` lines. CI runs on Python 3.12 and 3.15.
- The project ledger always has a SQLite index in the state folder (`ledger-store/<hash>.sqlite`). The text ledger stays the truth: a write appends and flushes its line, then updates the database. The database can be deleted at any time; the next command rebuilds it. After a crash a cut-off last line is moved to `<database>.cut-TIME`. A file that lost or changed a saved event stops every command and names the event. Read commands and dry runs write nothing.
- Code search refuses (exit 2) to rebuild an index written by another tool; `--force-root` replaces it.
- A full rescan of a filled code index reads and hashes files in a process pool (up to 4 workers, serial below 500 files); definition, outline and section lookups use indexes instead of full scans.
- Faster dashboard and reports on large ledgers: dashboard JSON -42 %, `report` -57 %, `tokens` -21 %; the process table is read once per status sync (macOS); JSONL rows are read line by line.
- Less CPU per command: known-project folders are resolved once per 10 s, `ps` starts without a fork on macOS, commands run the cycle collector less often, and `dashboard.py --json` prints one line without indentation. CPU time, each part measured on its own: path lookups -16 % on the dashboard JSON; `ps` start -15 % on the prompt hook; the other two together about -3 to -4 % on both.
- Calls to the server that end in a connection error, a timeout or a 5xx answer are tried up to 3 times within 5 s with the same request id; a 4xx answer is never repeated.
- `install` refreshes kit hook entries to the launcher form. A timeout that is still an old kit default (10, 5, 10000) becomes 8 s; a timeout you chose stays.
- Hook lines name the real compaction point (window minus the compaction margin) and warn when the last automatic compaction came more than 10k tokens from it. The dashboard compaction advice shows the exact `key = value` lines to change.
- Claude agents run with `--output-format json --verbose`, and their tokens are summed over every result of a session that was woken again.
- The local model probe of the prompt hook waits 2 s; a server that did not answer gives `LOCAL MODELS UNKNOWN`, an empty list `LOCAL MODELS UNAVAILABLE`.
- Every default test file imports `tests/kit.py` first, so a direct run uses folders of its own; tests run with `SESSION_MASTER_SERVER=off` by default.
- The main-context hook reminds once, at the hard limit; the precompact guard counts from the hard limit. A limit above the model window is lowered to the window minus 34000, and `context-tune` says so.
- `POST /providers/{id}/context-limits` takes `{"limits": {"master" | "agent" | "research": tokens | "recommended" | "max" | null}}` and returns `message`, `limits` and `window`; `context-limits-seen` returns `roles`; provider rows hold `limits`. `context-limits.json` and `context-limits-seen.json` have a new format; files of an older kit are ignored until the next computation.
- Dashboard layout: joined filter buttons, one-row panel headers at 1280 px, right-aligned number columns, dates as `YYYY-MM-DD HH:MM` in local time, star bookmarks, one "Settings" menu per provider, wrapped task rows on phones, compact execution-check pills and chart axis labels without ".0".
- Prompt hook: the scan for leftover programs, which runs on the first prompt after a pause, skips the path pattern when the path text does not occur (45-51 s -> under 1 s CPU on a project with a large process and command history).
- The dashboard page redraws only what changed: charts skip an unchanged refresh and lists keep unchanged rows. Main-thread CPU of an unchanged refresh -36 % at 1280 px and -58 % at 390 px; of a refresh with new data -36 % and -31 %.
- A request id is looked up in a table of the ledger database instead of by reading the ledger (26.7 -> 0.3 ms at 18,800 events).
- File claims (`lock-files`) are rows of the ledger database instead of `file-locks.json`; the first write moves the old file. Deleting the database by hand drops the claims.
- Shorter lock holds: views and the ledger are read before the lock, and the statistics archive no longer holds the master lock.

### Fixed

- Windows device-name checks no longer call `PurePath.is_reserved`, which Python 3.15 removed.
- One missed `ps` row no longer makes the master's own command report another master; an unreadable row gives `UNKNOWN`.
- Claim, verify and `health` no longer start the index watcher because of a record written by another tool's watcher.
- A process with an open stdin exits normally under Python 3.12 (daemon threads read raw file descriptors).
- Test servers no longer outlive their test folders.
- A ledger file that lost or changed a saved event no longer gives an opaque dashboard error: the API answers `ledger_error` with the event and the fix, without paths outside the project.
- **Create Snapshot** and the next seal finish a seal that stopped before its snapshot was written.
- A damaged ledger index and a cut-off ledger line are kept aside under a new name each time, also within the same second.
- The server's key, record and result files are replaced with a retry on Windows, where a reader can hold them open.
- Several `server --start` calls at once: the ones that lost the race report the running server (exit 0) instead of an error.
- Two projects on one computer: `server --start` always starts the project's own server, also while the dashboard of another project runs; a write whose server cannot start is queued at once instead of after 33 s.
- The self-test after an install runs every kit hook that the settings start through `hook.sh` or `hook.cmd`; a failing hook puts the old files back.
- Windows: checking a queue owner's process no longer sends Ctrl+C to the console.
- The note about the compaction window in the Limits dialog shows only for a provider whose settings file holds one (provider field `moves_compact_window`).
- A write whose server was killed is no longer saved twice when it is tried again: the ledger write checks the request id under the ledger lock.
- `context-tune --apply-host --dry-run` writes nothing.
- An unreadable or wrong-typed `context-limits.json` no longer breaks the providers panel.

### Removed

- The root scripts `dashboard`, `tasks-add`, `tasks-list`, `tests` and `update` (`.sh` and `.bat`) and `session-master-kit/session-procs.sh`. Use `python3 -I session-master-kit/kit_cli.py dashboard|server|update` and `python3 -I tests/run-packs.py`. The installer deletes unchanged installed copies.
- The commands `q-ask`, `q-topic`, `q-project`, `q-review`, `q-export`, `q-cost`, `q-rule`, `t-redo`, `t-size`, `t-wait`, `t-check`, `handover-age` and `command-audit`. Use the dashboard or its REST API; `q-reply N --project NAME` still sets the project of an undecided question.
- The search MCP server (`search-mcp.py`, `setup --mcp`), the test workers (`worker`, sweep hooks, dashboard rows and route), the docs benchmark panel, the helper-model re-sorting of search results (`--helper`, `--no-helper`, `helper_llm.search*`, `rerank_top_n`), the `decision` search and the `decisions`/`ledger` search sources.
- `shared_objects_cache.sqlite` and the example plugins that no install uses.
- The fallbacks for Python 3.8 to 3.11.
- Soft context limits and limits per model, in the settings, the tuning, the provider rows and the dialog, and the keys `context_tuning.min_hard_limit`, `context_tuning.max_hard_limit`, `context_tuning.compact_buffer` and `main_context.auto_compact.native_margin`. `context-tune` names leftover keys.
- The lease file of the file claims.

### Upgrade notes

- Install Python 3.12 or newer first (macOS `/usr/bin/python3` is 3.9), then run the upgrade with it so that the install records it: `/path/to/python3.12 -I <kit checkout>/session-master-kit/master.py install <project>`. Hook settings need no change.
- Ledgers written by earlier kits keep working; events of the removed commands stay readable. Scripts that called a removed command or root script should use the dashboard, its REST API or the entry points above.
- The first command after the upgrade builds the ledger index; to accept a hand-edited ledger as it is, delete `ledger-store/<hash>.sqlite`.
- Replace soft and per-model context limits by the role limits above; without a setting a role uses 150,000. Run `master.py stats backfill` once so that `context-tune` can assign older sessions to a role.

## 14.2.0 - 2026-12-21

This release runs Claude Code agents as separate processes by default, keeps the rules, docs and tools of each registered project apart, gives the master session ownership of its services, adds continuous questions, question renaming and ledger snapshots, and shortens master lock holds and ledger reads. Context also recommends the Concise output style and switching off unneeded built-in MCP servers for Claude Code, and warns when MCP servers load many tokens into every request; the search MCP server is off by default, and a daily preset tracks the size of the files every session loads. Claude Code agents start lean, hook notices repeat less often, and the dashboard search routes are removed in favour of the search commands.

### Added

- The first install of the kit in a project searches for the project's own icon (favicon, app icon or logo; SVG, PNG or ICO) and saves it as `dashboard.favicon` when one candidate is clearly best. The search is bounded in depth, entries and time and skips dependency, build, cache, hidden and backup folders. Nothing is saved when none or several candidates tie; the install prints the candidates and the setting to use. `--dry-run` shows the choice; an existing value is never replaced and upgrades do not search.
- `agent-run --provider claude` runs `claude -p --output-format json` as a foreground agent job. It supports model, effort, `--follow-up` through `--resume` on the saved session, the shared time limit, token usage from the JSON result, status files and the read-only git guard. The project's settings, hooks and permissions stay in force; no permission mode or hook switch is passed. See [Foreground agent jobs](INSTRUCTIONS.md#foreground-agent-jobs).
- A Claude child agent receives neither the parent session's identity variables nor an API key. The subscription login is used unless `"agent_api_keys": {"claude": true}` is set in the project configuration.
- **Ledger → Create Snapshot** compacts the configured ledger with the existing snapshot mechanism while holding the ledger lock. The full revision history is kept and no revision is added; an empty active file leaves everything unchanged. The REST endpoint is `POST /api/v2/ledgers/{id}/snapshot`.
- **Force rebuild embeddings** shows a Questions progress bar, archived conversations included, before the Docs progress. The `sqlite` panel returns `question_scan` (`processed`, `total`) during the Questions phase.
- Recurring preset `context-files` (opt-in, every 24 hours, priority low) adds a task to shorten the files every session loads: `AGENTS.md` first, the other provider instruction files, the handover file, the memory index, skill descriptions and MCP tool lists. The task text carries each file's size in bytes, as `start-load` lists them plus the project MCP configurations, and the change since the preset's last run. See [Recurring tasks](INSTRUCTIONS.md#recurring-tasks).
- **Context** warns when the verified master session differs from the settings the kit recommends for its provider: for Codex, 8 native workers per session (`agents.max_concurrent_threads_per_session`) and `approval_policy = "never"`; for Claude Code and Gemini CLI, the per-model compaction window or threshold that `context-tune` would apply. **Ask Master to apply optimized settings** only sends an inbox request for a console explanation; panel reads and requests never change settings or files. The REST endpoint is `POST /api/v2/context/ask-master`.
- The Claude Code recommendation also covers the output style: `outputStyle` = `"Concise"` (built-in) in the project's `.claude/settings.local.json` while no project, local or user settings file chooses a style other than `"default"`. `context-tune --apply-claude` writes it with the same lock and atomic replace as the windows, keeping all other keys; a style the user chose is never replaced, and global settings are never written. Claude Code uses the new style after `/clear` or a restart. Other providers are unchanged.
- The Claude Code recommendation also lists the built-in MCP servers that add their tools and instructions to every session that connects them: `claude-in-chrome` (a `deniedMcpServers` entry) and `claude-artifacts` (`enableArtifact: false`), both in the project's `.claude/settings.local.json`. A server already switched off at any settings level, an `allowedMcpServers` entry naming it, or any `enableArtifact` value counts as settled and is left alone. `context-tune --apply-claude` writes them with the same lock and atomic replace, and the new `--only ITEM[,ITEM]` (`windows`, `output-style`, `builtin-mcp` or one server name) applies the items separately. New sessions pick up the change.
- **Context window** warns when the MCP servers of a Claude Code master add more than `main_context.mcp_warn_tokens` (default 3000, `0` = off) estimated tokens to every request. The estimate (four characters per token) counts deferred MCP tool names, server instructions and the MCP tool schemas sent in full, read incrementally from the session transcript with the cached compaction reader; the notice names the total and the three largest servers. Providers whose session files do not show their MCP tools report nothing. The panel field is `context.mcp_load`.
- Registered projects keep their own rules, docs and tools. A `projects` entry accepts `hard_rules` (that folder's hard-rules file), `brief_template`, `pitfalls`, `docs` and `tools`. `rules --project KEY` prints the hard rules of KEY; without the option, `rules` follows `SESSION_MASTER_PROJECT_ID` or the working folder. A brief for a task of an added project names that project's hard-rules file, its `rules --project KEY --kind K` line, template, pitfalls, docs and tools folders. `projects` lists the resolved `hard_rules_path`, `docs_path` and `tools_path` of every key. Entries without the new fields and installs without a registry behave as before.
- The Agent hook refuses a brief whose agent belongs to a project with its own hard-rules file when the brief names neither that file nor its `rules --project` line.
- The PreToolUse hook refuses writes across projects. An agent of one project (by `SESSION_MASTER_PROJECT_ID` or the registry entry of its agent id) cannot edit, patch, redirect into, copy to or remove a file of another registered project. In the coordination home it may write only the status and briefs folders. Reads, paths outside all projects and the master session are not affected.
- Services of the master: the dashboard, the kit's index watcher and plugin services (`api.service`) belong to the master session. `claim` and `handover-start` restart a program started under a former master and start a missing one, with one line per service; after a compaction or a resume only a program that is not running is started. A program stopped on purpose, switched off in the configuration (`"services": {"NAME": {"enabled": false}}`), not confirmed or served by another project's master is left alone, and a failed start never fails the claim. `SESSION_MASTER_NO_SERVICES=1` switches them all off.
- The task loop starts a dead service of the current master again (at once, after 5 and after 30 minutes, at most three times an hour), with one inbox post each time, then reports once. `procs` and `status-all` list each service with its pid and owner.
- The agent watchdog reports once when a program still runs from the work folder of a finished agent. Nothing is stopped.
- A **Continuous** checkbox in the dashboard question conversation and in **Add question** (`PATCH /questions/{id}/continuous`, `continuous` in `POST /questions`). A continuous question stays open: `q-done`, supersession and every close are refused with one line naming the question, `q-handled` and status replies leave it open, `archive-state` keeps it, and ticking a closed question reopens it. Only the dashboard can set or clear the flag. The flag is a ledger event, so it survives snapshots and restores, and older kits ignore it. `q-list`, `q-show` and the API show it.
- The dashboard renames a question in place in any turn, open or closed, including after the answer. A pencil next to the title in the question dialog (or a click on the title) opens a field; Enter or Save writes, Esc or Cancel discards. `PATCH /api/v2/questions/{id}/title` takes `title` (1 to 120 printable characters on one line), the displayed `revision` and `server_id`, and the detail response reports `can_edit_title`. The change is one ledger `set` event: the question number, messages, turn, read receipt and inbox stay as they are, the revision advances, earlier events keep the old title, and lists, search, `q-show` and task links show the new one.
- A quick **Filter** field above the dashboard Questions and Tasks lists (it replaces **Search tasks**) hides non-matching rows while you type, in the page only, with no request: case and spaces ignored, commas for alternatives, a term matches the start of any word, `*` and `?` match the whole text. In Questions it searches every loaded question, also those beyond the row limit, and shows at most the row limit of matches. Hidden rows keep their state, counts stay, Escape or × clears it, and data refreshes keep its text and focus. See [Question conversations](INSTRUCTIONS.md#question-conversations).

### Changed

- A question shows the green **Answered** state as soon as the master wrote the latest message, also for a reply with `--ask` and for a question opened by the master. A message that still needs a decision adds the marker **Needs your choice**; options, default, `q-list` and the waiting queue are unchanged, and a new author message returns the question to **Waiting for master**. `master_replied` is now true for the opening message of a master-opened question.
- The default launch mode for new Claude Code agents is `process` (a saved project choice still wins). The dashboard shows the same default.
- Claude Code agents started by `agent-run` start lean: `--disable-slash-commands`, `--strict-mcp-config` with no MCP servers and `--tools Bash,Read,Edit,Write`. Project settings, hooks, permissions, deny rules and `CLAUDE.md` load as before. In a measured project the first request of a Sonnet agent fell from 39,387 to 22,891 tokens. `"agent_lean_start": {"claude": false}` restores the normal start; a list of tool names replaces the four tools. Per job, `--with-tools TOOL[,TOOL]` adds built-in tools, `--with-mcp NAME[,NAME]` adds servers of the project's `.mcp.json` (written to `claude-mcp.json` in the job folder) and `--full` keeps the normal start. A follow-up reuses the options of the first run; runs saved without them resume with the normal start. Other providers are unchanged and refuse `--with-tools` and `--with-mcp`.
- Outside search, the Questions panel lists Answered rows newest reply first, regardless of read status. Panel rows carry `reply_at`, the time of the latest master reply. Search results keep their ranking.
- The search MCP server is off by default and has one switch, `search_mcp` (default false). With it on, `smk setup` registers the server without `--mcp` and agent briefs name `search_docs` and `search_code` after the commands; with it off, briefs name only `doc-search.py` and `code-search.py`. Install, upgrade and master claims still leave host MCP settings untouched, so existing registrations stay. See [MCP server](INSTRUCTIONS.md#mcp-server).
- Shorter master lock holds. `archive-state` previews each target without the lock and takes it only for a target with work to do; report closing, the periodic sweep and the completion check read the process table once per pass, and the completion check reads it before taking the lock (a job about to be closed is checked again under the lock). A removed work folder is renamed to `.smk-removing-*` under the lock and deleted after the lock is released; the periodic sweep deletes leftovers of exited processes.
- Ledger readers in one process share one restore and one list of active records while the ledger files are unchanged. Writers still restore freshly under the ledger lock, and an append reuses that restore instead of reading the ledger a second time.
- Sealing a ledger segment also writes `<segment>.past` when its snapshot leaves out older question turns: those turns in one file, bound to the snapshot by checksum. A read that needs an older turn takes it from there instead of replaying the sealed segments; a missing or mismatched file falls back to the replay.
- The timing of status files is cached per file and read again only when the file changes.
- Fewer repeated hook notices. The provider block (policy, routing, quota, delegation, tier reminder, search index) comes in full once per session and again after a compaction or a new master claim; afterwards one `PROVIDER UPDATE:` line names only the lines whose meaning changed (a moving percentage is no change). The inbox line, plugin and task loop lines and the soft CONTEXT line repeat only when their text changes; the soft line comes once at the soft limit, then every 10k tokens. LARGE OUTPUT and LARGE FILE TIP are one short line, at most once per session and type. The Agent hook skips the tier reminder when the session already got it. Hard-limit, CRITICAL, cold-cache and watchdog lines still show every time. See [Hook notices](INSTRUCTIONS.md#hook-notices).
- Where the host compacts the session itself (a Claude Code `autoCompactWindow` the kit wrote), the CONTEXT lines ask to keep the handover current instead of asking for a new session.
- Task loop lines are one short sentence without the `task loop:` prefix, for example `Start T1, T2 (5 pending, 1 agent, 3 free; order claude, gpt).` and `Waiting: T2 — ...`. The fixed explanations (parallel start, own copies, provider order, how to silence a line) moved to [Task loop](INSTRUCTIONS.md#task-loop-plugin-task_progresspy). The prompt no longer repeats the task loop's inbox line; the main hook's inbox line and the stop hook carry it.
- Claude Code defaults: soft limit 115k, hard limit 150k, agent limit 150k, tuning floor 150k and `compact_buffer` 34000 (window 184000) for the top, mid and default tiers. The deep tier and other providers keep the general defaults.

### Fixed

- Copies for a task of an added project are made from that project's folder, also when `copies.source` names a source of the home project.
- Native Claude Code children now appear in the dashboard Processes panel and in `procs` while they work. A child's transcript is judged from its newest message records, not from the last line: bookkeeping records between messages and a closing tool result no longer hide it, and a final line larger than the read window is found with a second, larger window. Claude Code writes no closing record for a child, so `DONE` needs evidence: a final assistant record, the child's task notification (completed, failed or stopped) in the parent transcript, or a parent session whose process has exited. Without it the child is `RUNNING` while its last activity is under 30 minutes old and the parent lives, then `UNKNOWN` (a tool call without a result gets no longer allowance). `procs` uses the same evidence as the dashboard for registered children without a process.
- Child rows carry the description, task numbers (`T<n>` in the description), model and last activity from the child's `.meta.json` and transcript. Reads are bounded: 256 KB, then 2 MB of the child's tail; the parent transcript is read backwards in 1 MB chunks only down to the oldest unresolved child (at most 32 MB), and a long-lived process reads only the bytes appended since its last scan. Measured at 0.13 s for 15 children and a 5.5 MB parent transcript.
- The **Mark as Read** and **Mark as Unread** buttons of the Questions panel and the question dialog show they are unavailable while another dashboard write runs. Before, a click or Space on them was ignored without a sign; the button keeps its focus.
- Ordinary words in questions, such as `out`, `docs` or `tools`, stay plain text even when a project file or folder has that name. A name without an extension becomes a link when written as `./docs`, `docs/` or `"docs"`, or after `open`, `folder` or `directory`. Paths with an extension or a separator link as before.
- Adding a question from a dashboard that was started under a previous master no longer fails with a stale thread identity. The dashboard passes the current master's thread ID to the writer; other writers stay fenced.
- The Claude compact window from `context-tune` uses a model's applied limit even with tuning off, before the provider-wide `master_context` rule, matching the dashboard preview.
- Daily windows of recurring reminders keep their local start time across daylight saving changes.
- The daily improvement round skips a local provider whose model list is unavailable or whose top model is not installed, and names the reason.
- Native transcript timestamps with a UTC offset or fractional seconds of any length are converted to UTC instead of being read as UTC.
- `archive` help lists `--keep-dir` for both forms and states that archiving can delete job work folders without it.
- A keep-list that cannot be computed (for example an unreadable questions ledger) no longer counts as empty. Report closing, `archive`, the file part of `archive-state` and `keep_match` keep every folder and file; `keep-list` exits with an error. Previously the clean-up could remove the folders of kept jobs.
- A `t-done` interrupted between recording the task as done and marking the task loop's notice handled left that notice unread for good. Repeating `t-done` for the finished task now marks the notice handled before it reports that the task is not open.
- The Agent hook finds the registered agent of a brief whose status file carries the date that `brief` adds (`t1-job-20261221.md` for the agent `t1-job`): provider bindings, BLOCKED tasks and the task-name hint now apply to those briefs too.
- The dashboard, the index watcher and the keep-awake timer no longer keep the per-session variables of the session that started them (session and thread ids, process ids, messaging socket and token) or the `SESSION_MASTER_PROJECT_ID` of an agent, also not through a dashboard self-restart. The provider registry lists these variables (`service_environment`).
- `kit_cli.py dashboard --stop` records the stop, so a later claim or the task loop does not start the dashboard again until it is started by hand.
- `context-tune --apply-claude` no longer writes a compaction window far above the session's hard limit (435000 for a 150k session). The window took the largest sub-agent context cap (400k) plus the margin; it is now the model's hard limit plus `compact_buffer`, sub-agent caps never raise it, and a model without a limit of its own keeps its window.
- The CRITICAL precompact line comes once per prompt: `prompt-hook` and `main-context-hook` both carried it, and the second hook of a prompt now skips it.
- LARGE FILE TIP and LARGE OUTPUT no longer fire for pictures, archives and other binary files.
- Stopping the dashboard or the index watcher counts an exited process that its parent never reaps (state `Z`, for example under a container whose PID 1 is `sleep`) as stopped, so the next start no longer fails with "ownership or exit unconfirmed". Without `/proc` and without `ps` the stop still fails closed and says that the process state is unreadable.
- With no claimed master, the master election no longer picks the worker of a running `agent-run` job (or a child of it) as the youngest session, which refused the registration of a second job started in parallel.
- A write into another registered project is refused with the cross-project reason even when that project's agent holds a file lock on the target; the file-lock reason suggested `unlock-files`, which cannot make the write allowed.
- `index-watch.py start` on Linux no longer fails now and then with "child identity unconfirmed": right after the start, `/proc` can show the new watcher with an empty command line for a moment, so the start reads it again for up to 2 seconds and still accepts only a full match.

### Removed

- The dashboard search routes `GET /api/v2/index/code`, `GET /api/v2/index/docs`, `GET /api/v2/index/{code,docs}/status` and `POST /api/v2/index/{code,docs}/update` are gone and now answer `404`; search with `code-search.py` and `doc-search.py` (`index` to update), or the optional MCP server.

### Upgrade notes

- Projects that set no Claude limits get the new Claude defaults above; values the project sets (`main_context`, `agent_context`, `context_tuning.min_hard_limit`, `compact_buffer`, provider rules) still win. Run `context-tune --apply-claude` once to replace a window written by the old computation.
- Scripts or plugins that matched the old task loop texts (`task loop: N pending`, `task loop: waiting `) should match `Start ` and `Waiting: ` (`START_PREFIX`, `WAITING_PREFIX` in `task_progress.py`).

## 14.1.0 - 2026-12-20

This release adds manual embedding and consolidation controls, normalizes cached embeddings, gives the task loop native-agent evidence and records master lock timeouts and slow task-loop rounds.

### Added

- **SQLite → Force rebuild embeddings** regenerates vectors for eligible Markdown files and all Questions, including archives, with the configured local model. It works when a search switch is off, regenerates vectors that are already cached, replaces each batch only after inference succeeds and leaves search settings unchanged. The REST endpoint is `POST /api/v2/sqlite/embeddings/rebuild`; the `sqlite` panel reports `embedding_rebuild`.
- **SQLite → Run consolidation check now** checks cached document embeddings once and sends up to five unseen groups to the master inbox. It respects excluded pairs and leaves the daily schedule, settings and documents unchanged. The REST endpoint is `POST /api/v2/sqlite/consolidations/run`.
- **Add question** has a **Bookmark this question** option. `POST /api/v2/questions` accepts `bookmarked`, which saves the bookmark in the same write as the question.
- A timed wait for `master.json.flock` that expires writes one advisory `LockTimeout` line to `<state_dir>/hook-errors.log`. The line gives the lock, registered command, waiting PID, wait time and the recorded owner's state and age, and omits command arguments, message text and paths. See [Lock diagnostics](INSTRUCTIONS.md#lock-diagnostics).
- `task-loop status` shows the current phase and its elapsed time. After 60 seconds in one round, status and the next eligible prompt name a slow tick, and an overdue heartbeat is reported separately. Neither diagnostic restarts the loop or changes the recovery threshold.

### Changed

- Docs and Questions store unit vectors and normalize each query once, so the dot product gives cosine similarity regardless of the model's output scale. Older cached vectors convert without a model request at the first writable use, such as the background indexer or Questions search. Read-only Docs searches normalize them in memory. Float32 rounding can change the order of near ties. See [Embedding cache upgrades](INSTRUCTIONS.md#configuration).
- Interactive Docs and Questions searches allow five seconds for semantic ranking before falling back to keyword results. Background batches keep their 15-second budget.
- Periodic task verification and **Processes** share one native-agent matcher (`smk/agents/native.py`). A live match confirms activity for a registered native worker, and hourly reminders for linked tasks wait for the next verification sample. A native finish alone leaves the assignment reserved until the worker reports or the master closes it.
- The launch mode for new agents moved from **Providers → Settings** into each provider's **Model tiers** dialog. It saves immediately, while **Save tiers** and **Use project defaults** apply only to models and effort.
- Concurrent dashboard readers queued behind a write share one live collection, and task tiers are resolved once per collection.
- The work sweep selects the folders of the requested jobs instead of collecting every folder first.

### Fixed

- An archived agent attempt uses its recorded result instead of rereading a status file that may have changed.
- A finished agent whose worker PID was reused by an unrelated process is no longer reported as stalled when a start token proves the original worker exited.
- Adding a question from the dashboard reports a failure when the writer exits without publishing the expected question number.
- The standalone `task-loop-check` and the background loop's first snapshot load the ledger host before reading task progress, so both see the same ledger as the running loop.

## 14.0.0 - 2026-12-20

This release lets each project choose how agents start, shows native agents in the dashboard, and adds optional search feedback. Read **Breaking changes** before upgrading if you edited `plugins/task_progress.py` or maintain plugins that register `loop_tick` callbacks.

### Breaking changes

- Save local edits to `session-master-kit/plugins/task_progress.py` before upgrading. The installer replaces the enabled plugin at its standard path, warns before and after the replacement, and keeps no backup after success. Reapply customizations to the new copy.
- [Plugin API 11](PLUGINS.md#53-periodic-plugin-work) requires a positive integer `interval_seconds` on every `loop_tick` registration. Declare `requires = ">=11.0"` and use `api.on("loop_tick", callback, interval_seconds=1)` to run on every ordinary round. Check migrated plugins with `master.py plugins --check`.

### Added

- **Open tasks → Task Loop** shows who supplied each condition. You can adjust the interval or disable individual plugin callbacks.
- **Providers → Settings** lets each project choose how agents start. Codex defaults to fresh native sessions. Claude and all other providers default to Auto. Claude also supports fresh native sessions, and Codex can inherit the conversation. Unsupported native modes fall back to a separate process.
- **Context** and **Processes** show native agents for Codex, Claude and Antigravity. The dashboard matches them to registered jobs to avoid counting the same agent twice.
- The task loop suggests up to five groups of similar documents daily using cached local embeddings. Review suggestions in the inbox, exclude false matches with `master.py doc-exclude` and see consolidation history under **SQLite**. Suggestions are on by default and never edit files.
- Optional Docs feedback lets agents flag a useful search result. **SQLite** shows report coverage and compares the top three hybrid and keyword results for each reported search. Requesting six results is optional and lets the comparison cover the top three of each ranking. The labeled benchmark also shows wins, losses and ties for the same queries.

### Changed

- First installs in unconfigured projects enable Claude Code, Codex and Ollama for delegation. Agents can send project content to those providers. Review [Providers](INSTRUCTIONS.md#providers-and-quotas) before delegating, especially if you use a different host. The kit warns at 5% quota remaining and skips exhausted providers at 2%. Upgrades preserve saved settings.
- Local embeddings default to `qwen3-embedding:4b-q8_0` when the model setting is absent. Explicit choices are preserved. Background batches have 15 seconds to finish while interactive searches keep their two-second limit.
- Live dashboard panels refresh independently of usage statistics. Concurrent requests share the same statistics calculation.

### Fixed

- A nested agent that quotes its parent’s status path can no longer replace the parent’s registration.
- When local Ollama model discovery times out, the dashboard suggests retrying instead of prompting for installation.

## 13.2.2 - 2026-12-20

### Fixed

- The SQLite panel now lists the dashboard’s temporary ledger cache as `shared_objects_cache.sqlite` and shows its details. The cache was previously named `facts.sqlite` and was missing from the panel.
- Dashboard statistics refresh faster on large Codex histories by skipping unrelated messages and tool outputs before JSON decoding. Request totals, timings, compactions and agent links are preserved.

## 13.2.1 - 2026-12-20

### Added

- When local semantic search needs setup, the SQLite panel offers **Ask Master for installation**. The button sends the master an inbox request to set up Ollama and the embedding model.

### Changed

- With Ollama enabled, Questions and docs now use the local `all-minilm` embedding model when `general_settings.ollama_embed_model` is absent, including after an upgrade. An explicit empty string disables embeddings. Existing model choices are preserved.
- Keyword search always runs. Questions and docs can add local semantic matches independently. Both `semantic_questions` and `semantic_docs` default to true. Docs queries now combine rankings automatically when local embeddings are available. Use `--no-hybrid` on the command line or `hybrid=false` in MCP or REST for keyword results alone.
- The dashboard asks for confirmation before saving an embedding model change. Saving a new model wakes the background worker immediately, even during a retry delay. It refreshes the enabled collections and reuses matching cached vectors.
- The changelog opens with the latest dated release.

### Fixed

- Dashboard restart checks load the API without waiting for a full usage report.
- The SQLite panel loads separately from usage reports. It shows known databases while it checks nested folders in the background.

## 13.2.0 - 2026-12-20

### Added

- Questions search can find paraphrases with a local Ollama embedding model. Enable Ollama and set `general_settings.ollama_embed_model` to combine semantic and BM25 rankings. Exact question IDs bypass the model. Keyword search still works when the model is unavailable.
- Agents can request hybrid docs search with `--hybrid` on the CLI, `"hybrid": true` in MCP or `hybrid=true` in REST. Standard docs queries keep their existing ranking.
- The **SQLite** panel shows docs scan progress, the active Questions search mode and a **Memory** badge for in-memory databases. Projects with [labeled docs queries](DASHBOARD-API.md#docs-benchmark) can compare top-three accuracy for BM25, semantic and hybrid search. Unavailable scores appear as dashes.
- The configuration template uses provider-neutral folder examples and documents how to choose files for the code and docs indexes, embedding cache and shared ledger. Changing a path leaves existing files in place.

### Changed

- The dashboard prepares embeddings for questions and Markdown under `docs/` in the background. Newly answered questions take priority.
- The **SQLite** panel calculates RAG usage and timing over the latest 1,024 successful reads per tool and route in the selected scope.
- Saving an answer reuses verified ledger data from the same revision through a temporary SQLite cache, reducing repeated reads.
- After a successful migration or reinstall, the installer removes the legacy `task_progress.db` only when the version 2 ledger contains the complete progress history, saved state and corrections. It checks sealed segments even when a snapshot is available.

### Fixed

- Task history preserves failed checks when a pass and a failure share a timestamp. Merge records, check records and traces accept task IDs with a `T` prefix.
- Related-question hints respect the project and topic. Decision exports preserve literal equals signs.
- Dismissing a dashboard notification no longer activates the panel underneath it. The **Drift** tooltip in Open Tasks explains automatic reconciliation by the task loop.

## 13.1.0 - 2026-12-20

### Added

- The dashboard's **Ledger** panel shows file size, revision count, activity since the last verified snapshot, and sampled lock wait and hold times. Click the filename to read the active JSONL file in a new tab.
- The task API accepts `?view=current` for current details and `?view=history` for the trace and recent progress reports. Requests without a view retain the existing response.

### Changed

- The dashboard opens current task details first and loads history on demand. Live task summaries share preference and status lookups. Paired task and question updates share a ledger read.
- Installation previews show planned ledger conversions and local ignore rules. Master claims report missing plugins only when configured or previously installed.
- The session guide and brief templates separate the steps for starting a session, dispatching workers, and following up on their results.

### Fixed

- Failed or unverified successors leave a handoff visible in `status-all`. Completion reminders recognize recorded zero usage and closed ledger tasks.
- A worker timeout preserves the worker's identity when cleanup cannot confirm that its process group stopped. The launcher returns 124 and leaves the run available for recovery.
- Cleanup remembers finished runs across large registries and distinguishes new runs that reuse a name.
- Hook updates preserve user commands that mention a kit hook. Filtered inboxes point to the command that lists all messages.
- Terminal output filters control characters in messages and fallback diagnostics. Blocker dates reflect the last recorded change to the displayed note.

## 13.0.1 - 2026-12-20

### Fixed

- The **Export decisions** switch on a Questions topic now waits up to five seconds for a busy writer. Topics in projects with the same display name keep separate settings.

## 13.0.0 - 2026-12-19

### Breaking changes and migration

- Stop older dashboard and task-loop processes before upgrading. Run `master.py install PROJECT` from the complete kit or use `update`. Restart those processes with the upgraded kit. Earlier versions cannot read the new ledger.
- The installer converts existing events, archives, task progress, run usage and model assessments to ordered version 2 revisions. It imports Markdown when no ledger exists. It checks the staged history before replacing the ledger and regenerating the views. Resolve conflicting records before retrying. Update custom readers that expect one question or task event per line.
- The installer replaces the stock task progress plugin. Resolve any local SQLite progress writer flagged by the installer before retrying.
- Removed `--rollback` from `install` and `update` and the `rollback` argument from `install_kit`. Successful upgrades discard their temporary recovery files. Failed upgrades still restore automatically. Retry an interrupted install with the original install command. Backups saved by older releases remain untouched.

### Added

- Installer previews and master claims report project plugin drift, skip exact matches and retain proven outdated example hashes across successful installs. Ledger migration continues to replace the recognized stock progress plugin.
- Codex runs accept `--no-runtime-limit` to remove the runtime cap while keeping startup and cancellation checks.
- Search question titles, topics, projects, references and conversation history, including archived questions, in the Questions panel or with `GET /api/v2/questions/search?q=...`. Open a result directly or switch between the normal list and the last results for the selected project.
- Task rows and details show outstanding questions, workers and waits before closure. The dashboard shows retry information for blocked work. Lock diagnostics identify the holder when available.

### Changed

- A command publishes its related changes in one revision. Question waits, supersessions and run reservations take effect with their parent changes. Sealed history and snapshots support replay. A damaged or missing revision stops replay until the history is restored.
- New user replies return to the master's queue. The Questions dialog offers an editable OK draft alongside other choices and explains when the handling indicator clears.
- The ledger comparison runs independent reads concurrently on isolated copies and compares results in the original order.

### Fixed

- Preserve the previous Codex log when a job resumes or reuses a name. Protect live file claims when a caller has no session ID.
- Store task closure and release trace together. Ignore ambiguous push references.
- Question saves distinguish a busy writer from an unconfirmed result. A confirmed save reports its question number even if the inbox notification fails. Check Questions before resending an unconfirmed submission.
- Task loading and refresh failures preserve the last list for the selected project and offer Retry. Timed-out reads show the last successful refresh. A busy inbox leaves the unread count unavailable while other panels load.
- Report panel and task-loop failures separately. Preserve unknown usage and quota values and account for time zones in reset times.
- Repeated run reports can fill in missing duration without counting tokens twice. A completion retry counts file and line changes once. Device attribution requires the full work path when the launcher PID is unknown.

## 12.6.2 - 2026-12-19

### Fixed

- The Questions panel now shows every green **Answered** row above the topic groups, even after you mark it as read. Filters still apply. The row limit counts only the remaining questions.

## 12.6.1 - 2026-12-19

### Fixed

- The Questions panel keeps the green **Answered** button after you read a master reply, including replies with one-click choices. **Your turn** appears below the button when a decision is still pending. Opening the conversation keeps the choices available.

## 12.6.0 - 2026-12-19

### Added

- On master claim or reclaim, install the incoming provider’s project hooks and refresh existing hook files for other supported hosts. Templates cover Claude Code, Codex, Copilot, Cursor, Gemini CLI, Antigravity, Windsurf and Devin Desktop. The `master-hooks` inbox notice lists paths, events and results. SMK backs up existing files before changes and reports failures without undoing the claim.
- `master.py hook-status` compares project settings with hook templates. Supply `--host-report FILE` to check trust and enablement. The command shows recent execution from the report or local command audit.
- Wake an idle Codex master from the task loop with one fixed reminder when unread task-loop or dashboard notices exist for the current claim. Delivery tracks queueing, the next turn and inbox acknowledgement separately, warns once when stalled and never replays an uncertain attempt. Pause and stop, provider settings and quota apply. `task-loop status` shows the latest delivery.
- Antigravity now supports `PreInvocation` hooks in `.agents/hooks.json`. With `main_context.auto_compact` enabled, SMK requests `/compact` in Antigravity or `/compress` in Gemini CLI at the hard limit. Execution depends on host support.
- `master.py report --weekly` summarizes task outcomes and decisions from the ledger. Use `--by task` or `--by questions` for one breakdown and `--md` to save it.
- External workers can register a process ID and start time with `agent-add --worker-pid PID --worker-start START`. Reuse `--run-id ID` when retrying `agent-done` to count usage once. Later runs of the same job retain their own totals.
- `q-done` marks master closures with `closure: "master"`, so reports no longer count them as user decisions.
- The dashboard API adds `in_review` to `GET /tasks` and `linked_tasks` to questions. `GET /tasks/{id}` and reopen now work beyond the 50 most recent completions in the current ledger. Agent rows show `drift` evidence, and `recurring_error` flags unavailable recurring entries.

### Changed

- `q-handled` separates new from unchanged answers, keeps the original note on a repeat and refuses a batch containing an untracked number.
- Forced replacement in `agent-done` and `merge-copies` saves the earlier report as `JOB.prev-HASH.md`.
- A time-only run reports unknown tokens instead of zero, and partial totals are marked. `t-done` and `t-prerelease` warn about unfinished linked agents or missing token counts without blocking.
- `ready_to_merge` remains as a legacy alias of `in_review` and does not imply merge readiness.
- Dashboard write validation is stricter. `PATCH /tasks/{id}` requires `version`. Start, pause, resume, prioritize and reopen reject non-empty bodies. Close, answer, follow-up and quota requests reject unknown keys or wrong types with `400`. Quota rejects an invalid percentage or window with `422`.

### Fixed

- Resolve the project root before checking Gemini hook settings for links.
- Hook refresh and `hook-status` now use the running kit’s templates when the kit is outside the project. The generated commands keep the correct project even when the host runs them from another directory.
- Question reports distinguish decisions already made from wait times for the latest follow-up. Reopening a question no longer makes the report say that nobody answered it.
- Dashboard refreshes retry timed-out reads and update the last successful refresh time only after all phases finish. Writes are never retried automatically.
- Hide time-based progress estimates for inactive workers. Show stale heartbeats separately from worker state.
- Prevent a late completion from taking a replacement worker's file claims or forwarding its stale reports.
- `agent-done` checks only the completed job’s work folders and copies during cleanup. Shared folders and nested copies remain protected.
- The claim summary counts unread posts without attributing new hook reports to earlier sessions.
- Plugin processes can use their default log when the system resolves a temporary folder through a path alias on macOS.
- Display malformed inbox text safely and count handled posts correctly.
- `merge-patches` rejects empty patch paths and unterminated lines before end of file.

## 12.5.0 - 2026-12-19

### Added

- `master.py merge-patches` helper (`smk/copies/patches.py`) to apply a batch of review `.patch` files onto a clean candidate copy with pre-flight conflict reporting and dry-run support.
- Pure 3-way text merge module (`smk/copies/merge.py`) split out from `smk/copies/copies.py` with zero disk/state dependencies.
- Default hourly task-loop reminder (`"go through active tasks and close released ones"`) with configurable `close_released_prompt` / `close_released_every_seconds` settings.
- Shared reusable temporary project factory in `tests/kit.py` built on real `smk.project` layout.
- Installer upgrade headlines now call out `Action required: STOP AFTER:` when the brief-hook requirement is enabled, with configurable `brief_hook.require_stop_after`.

### Fixed

- Fixed detached `task-loop` recurring rules (such as `kit-enhancements` and `status-sync`) being blocked by the master lock on `docs/ledger.jsonl`, including compatibility with preserved older `task_progress.py` plugins.
- Added brief jittered retry-on-busy for `master.json.flock` to prevent transient lock failures during concurrent master/hook runs.
- Collapsed/hidden resolved `waits: version X (closed)` tags on task rows in CLI `t-list` and Dashboard v2 (with tooltip on dependency badges).
- Fixed eager `_load_file("master")` default evaluation in `smk/dashboard/shared.py` and updated `ARCHITECTURE.md` module inventory and dynamic upward-load checks.

## 12.4.0 - 2026-12-18

### Added

- Kimi Code (`kimi`) provider adapter (`providers/kimi.py`) with CLI/config/session detection, foreground stream-JSON jobs, handover skill support, and read-only quota tracking (5h/weekly/monthly limits, reset times, 300s cache).
- Master-session token-saving automations: auto-acknowledging matching inbox posts on `q-reply`/`t-done`/`t-est`, automatic `REVIEW` transition for clean `STATUS: DONE` workers, and inlining the latest author message (up to 400 chars) in pending question hooks.
- Compact CLI and batch commands: `t-list --state open --active` / `--no-prerelease`, `brief --out FILE`, atomic multi-ID `t-done` and transactional `t-est N[,N] --state S`, `copy-prewarm`, and read-only `release-check`.
- Dashboard state-change controls: one-click Approve & Close on eligible `REVIEW` tasks, Pause/Resume controls on registered workers, and live Ready-to-merge counters with tooltips.
- Automatic worker overrun guardrails: pack/coverage start caps, 60-minute default foreground wall-clock limit with child cleanup, required `STOP AFTER` brief line, >45m active-child watchdog warnings, and stale copy base-SHA warnings.
- RAM-backed temporary test runs (`--tmpfs` in Docker, RAM disk on macOS), displayed warning when the master session runs below top/deep model tier, and automated Gemini compaction limits & pre-compaction hooks.

### Fixed

- Updated Gemini default model tiers in kit defaults and aligned provider CLI effort expectations.
- Fixed `status-all` reporting `FAILED`/`BLOCKED` agents as `DONE` or finished agents as `QUIET`, `agent_completion.active()` counting the owner PID, late progress writes reopening closed tasks, leading `(` in hook-registered status paths, and silent master-lock rejections on recurring rules.
- Isolated kit test state folders and added verified stale-test-state cleanup in periodic maintenance; ensured immediate `not handled yet` tagging and inbox notice on user question answers; verified Python 3.8 compatibility across all kit modules.

## 12.3.0 - 2026-12-18

### Added

- Multi-device worker scheduling (`smk/workers/`, `smk/agents/devices.py`) with allowed device tags, pause/continue controls, and dashboard machine/device status.
- Fast working-copy creation with APFS directory clonefile on macOS and ext4 hard links for read-only trees on Linux.
- Multi-project dashboard listing with a home-only registry, Questions first-lines preview, and dashboard UI enhancements.
- Upgrade notes generation for installers, `claim` after upgrade, and uniform `handover-session-master` skill naming across providers.
- Home-install git guard and one-shot gate (`smk/session/git_gate.py`), unified session-id normalizer across providers (`smk/session/identity.py`), and once-per-session model tier notices (`smk/session/tier_notice.py`).

### Fixed

- Hardened external agent registration and shared PID collision handling, multi-provider launcher and owned child cleanup, and task dependency / silent-BLOCKED detection in the task loop.
- Bounded HTTP request sizes, diagnostic outputs, registered write paths, and update handoffs; improved test result accuracy, workdir assertions, reporting, copy status-file handling, and README version verification.

## 12.2.0 - 2026-12-18

### Added

- Parallel integration test runner with isolated worker processes, layout and ledger replay shards, `SOLO` exclusion, optional load-gated scheduling (`SMK_TEST_MAX_LOAD`), and measured timing hints (`tests/timings.json`, `tests/save-timings.py`, `tests/README.md`).

### Fixed

- Plain `q-reply` returns an author thread to unread `Answered` at the front of the queue using ledger order; consecutive author follow-ups keep the dialog open and each emit an inbox notice.
- Isolated coverage startup and combine in `tests/coverage.sh`, cleared inherited `MASTER_NO_STATS` in stats checks, added parent/child Time Machine exclusion verification in `tests/integration/check_system.py`, and hardened watcher, lock-timeout, project-identity, and master-notes test fixtures.
- Propagated ledger replay thread exceptions, enforced `MIN_EVENTS` before reporting `PASS`, and aligned the README version banner with `VERSION`.

## 12.1.0 - 2026-12-18

### Added

- `maintenance --part agents` repairs bracketed status paths, closes inactive jobs and holds handed-off work until its references clear. Plugins can observe `loop_tick`.
- `sweep-work --audit` reports unarchived artifacts. Normal sweeps retain unique files outside the results selection. Explicit `--disposable` and `--dedupe` modes clean configured cache directories or clone verified duplicates.
- `agent-run` launches and resumes Codex and Gemini jobs with configurable model tiers by kind, automatic registration, quota checks, working-copy validation and process-group timeouts. Run history includes elapsed seconds and token totals across bounded Gemini continuations.
- Find tools by purpose, read usage examples and search dated decisions or ledger answers with the opt-in [project catalog](INSTRUCTIONS.md#project-catalog). Both indexes support named queries over project-supplied JSONL records.
- Find Java assignments with `code-search.py writers NAME`. Use `--no-init` to exclude declaration initializers. MCP and the dashboard expose these searches and document headings (`toc`) through the existing index endpoints.
- Optional command audit pairs shell calls and groups permission requests, reported denials and kit blocks by cause and command shape. The local log excludes command text and tool output. Provider settings and permission decisions stay unchanged.
- Compare recorded usage and context by job kind with `report --baseline FROM..TO --current FROM..TO`.
- Run resumable test packs, verify installed files and collect changelog drafts with `tests/preflight.py`. Inspect saved or hosted workflow runs with `tests/ci_summary.py`.
- Compare search, hook and dashboard performance on seeded projects with `benchmark/compare.py`. Manual browser checks cover unsent answers, filters and agent output.
- Use `master.py t-snooze N SECONDS` to defer stall and quiet-agent warnings for a running task. The deadline appears in `t-progress` and the dashboard. Changing the task state cancels the snooze.
- The task loop posts a linking command once per unassigned agent run. The dashboard marks these agents **Unassigned**.
- The background task loop renews the one-hour keep-awake request while tasks or agents are running. Set `task_loop.keep_awake` to `false` to disable renewal.

### Fixed

- Dashboard reads use the enabled progress plugin and leave progress and file claims unchanged. The task loop checks run ownership before correcting progress and records each correction with its history. Update the project copy of `examples/plugins/task_progress.py` to enable these checks.
- Dashboard refreshes after a write no longer reuse a pending pre-write snapshot or its agent output and compaction sources. Task creation reports a known task number even if saving progress fails.
- When merge tests fail, `merge-copies` now includes up to ten failing files and unittest names plus the log path in the `STOPPED` line and the task's check event. This applies to both batch and per-copy checks.
- The Providers panel and `provider_quota.py status` show a sign-in command when a quota probe reports an expired or missing login. The kit hides stale balances and blocks new jobs for that provider until a successful check.
- The task loop keeps the plugin's database connection open so later ticks can reconcile tasks when agents finish.
- Dashboard task cards show running models and progress block reasons. Fallback progress for a running agent uses the current run and a minimum estimate of 30 minutes. A resumed task ignores an earlier pause note, and named label filters exclude unassigned tasks.
- `agent-add` preserves launch details when linking a running agent. `status-all` recognizes blocked reports, and both `status-all` and `t-list` include progress block notes.

## 12.0.0 - 2026-12-18

### Upgrading from 11.9

- **Keep your scripts and hooks.** The entry files still work at their existing paths, including `master.py`, `ledger.py`, `dashboard.py`, the search scripts, `*-hook.py` and `statusline.py`. Commands, hook payloads, configuration and state files keep their existing formats.
- **Keep your plugins.** The 11.9 plugin API remains available. A compatibility layer forwards legacy `master.py` names. Run `master.py plugins --check` to find references to forwarded or unknown names. These notes do not affect the exit code.
- **Update with `master.py install PROJECT`.** The installer preserves project plugins, briefs and configuration. It copies the package first, writes `VERSION` last and tests the installed modules in a temporary project. A failed self-test triggers automatic rollback. Use `master.py install PROJECT --rollback` to restore the previous kit manually.
- **Check local changes to retired files.** The installer saves unchanged copies of the old `master_*.py` parts, `project_registry.py` and `readers/` files for rollback and removes them from the installation. It reports modified copies and leaves them in place unless you pass `--prune`, which moves them to `.state/pruned-<time>/`.

### Added

- Use `q-add --approval --all-pictures` for a single decision on a set of pictures. For alternatives, the dashboard labels each choice and explains why **Approve** is disabled until a picture is selected.
- The [architecture guide](ARCHITECTURE.md) maps the packages, traces a command and explains where to add extensions.
- Add a **Tour** button to the dashboard top bar: a guided tour of eight steps (overview, Questions, Tasks, Context window, Providers, Token Usage, header controls) with a dimmed page, a ring around the area and a small card; keyboard control (Enter/Right, Left, Escape), steps with a hidden target are skipped, no data, setting or layout changes. The default test `test-kit-dashboard-tour.py` checks the steps against the page; `tests/integration/check_dashboard_tour.py` runs the tour in headless Chrome at 1280x720 and 390x844, dark and light.
- Add `master.py optimize [--list|--dry-run|--apply|--undo]` and the opt-in config section `system_optimisations`: a pack of reversible measures on the kit's own work and copies folders at every session start (standard `CACHEDIR.TAG` file, Time Machine exclusion on macOS, "not content indexed" attribute on Windows, free-space warning with the largest removable folders, start of the folder clean-up when due, fast-copies report). The session start checks within 0.8 s and prints at most one line; commands and folder sizes run in a detached low-priority child. `setup` asks once; without an answer it stays off. `--undo` takes back what the kit set.
- Show **Fast copies: on / off / unknown** next to the compaction count in the Context window panel, with a tooltip on copy-on-write clones and the reason when off. A background probe clones one temporary file from the state folder into the copies folder, once per pair of volumes every few hours; `context.fast_copies` carries `{state, reason}` in the API and `dashboard.py --json`.

### Changed

- The CLI, project and session management, agents, plugin loader, ledger, dashboard, provider registry and hooks now live in [`session-master-kit/smk/`](ARCHITECTURE.md#layers) alongside platform helpers, readers, working copies, usage reports, search, maintenance and installation. The wheel includes the same package. Provider implementations remain in `providers/<id>.py`. Use the entry files and plugin API for integrations because internal modules may move.
- The import test enforces package boundaries and flags process exits outside the CLI in `smk`.
- The ledger, session statistics, reports and dashboard share local and UTC timestamp handling.
- Library functions report command failures through `KitError`. Hooks record unexpected errors in `<state_dir>/hook-errors.log` without saving payloads.
- When `sqlite-metrics.jsonl` exceeds 256 KiB, the kit keeps the latest 1,000 rows per tool and access method so command-line traffic does not displace MCP and REST usage.
- `index-watch.py stop` waits up to five seconds for the watcher to exit before forcing it to stop.
- `kit_cli.py dashboard` loads the installed project's provider registry in a child process. `after-demo-watch` loads the state file module at startup.
- If the state folder is unwritable, `master.py` exits with code 1 and names the folder and the `SESSION_MASTER_DIR` and `state_dir` overrides. Hooks exit silently with code 0.
- `agent-done` reports whether it kept or removed the work folder and keeps it for partial or bad results. Both `agent-done` and `sweep-work` protect folders with unfinished status files, open linked tasks or another job that still needs them.
- Render the "Export decisions" option of the Questions panel and the question dialog as a toggle switch (`form-switch`, `role="switch"`) with horizontal padding and no text wrap.

### Fixed

- Include legacy token ledger rows with a parenthesized note after the date or time in reports and dashboard totals.
- Keep category totals stable across reports by resolving ties between equally frequent agent categories in ledger order.
- Exclude `.state` folders and Python bytecode caches from working copies, refreshes and merges, including entries in older manifests.
- Count an answer followed by a reopen or an ask as handled by that action in the question list and the task trace: the "not handled yet" badge (`answer_handled`) now follows the same rule as `unhandled_answers`, and shows only for the newest answer without a handling receipt.
- Reserve the built-in names `index-use`, `models`, `projects`, `q-export`, `q-read`, `q-review`, `q-topic` and `results` so plugins cannot replace them.
- Read the UTC `start` timestamps of the session-stats ledger as UTC in the provider self-test (they were read as local time, shifting the 7-day in-use window by the zone offset).
- `tests/coverage.sh` includes relative file paths when calculating package coverage with `--modules`.

## 11.9.0 - 2026-12-17

### Added

- Add the recurring preset `question-review` (`mode: "questions"`, opt-in via `task_loop.recurring`): once per interval the task loop posts one nudge to the master's inbox that names up to eight open questions asked or changed more than `min_age_hours` (24) ago, with hints from recorded facts (all linked tasks finished, newer open question on the same topic, asked more than `stale_days` (7) days ago, answered but not handled) and the instruction to close answered or obsolete ones with a reason. No task and no agent; nothing while the previous nudge is unread or the loop is paused. `q-done N "reason"` now stores "Closed by the master: reason", visible in `q-show`, `q-history` and the closed list.
- A question dialog shows only the pictures added in the newest round (after the latest answer) and no longer reshows earlier ones; "Earlier pictures (N)" opens them on demand and loads nothing until then. Every question event records its pictures (relative path, size, content hash); old events fall back to the file time. `q-reply`, `q-reopen` and `q-edit` take a repeatable `--picture PATH` that counts as new in that round. The detail endpoint adds `earlier_pictures`, `earlier_picture_count` and `picture_round`; each picture gains `new` and `round`.
- Add recurring tasks to the task loop (opt-in `task_loop.recurring`, preset `kit-enhancements`): an entry with `every_hours` (minimum 1, default 24) or a daily `window` adds one dated task to the ledger when due and the loop nudges the master as for any pending task. Never a second open task per entry, one catch-up after a sleep or restart, last run in `recurring-nudges.json` under a lease, nothing while the loop is paused or disabled, one warning for an invalid entry. `ask_providers` names the top model of each provider that is usable now (installation, enablement, allowance, reserve rules) and lists the others with the reason. `master.py recurring [list]`, `recurring dry-run [ID]` and `recurring run ID`; `status` and the Tasks panel show configured entries. Without the key nothing changes.
- Run `python3 -I examples/tour.py` for a 90-second offline tour: invented events rendered like `t-trace`, each step linked to the kit file that does it; it needs no provider and writes nothing.
- `setup` prints the state folder, inbox and copies folder the project will use.
- Reserve scarce allowance with the opt-in `provider_quotas.reserve.<provider>` section (`floor_pct`, `kinds`, optional `hard_stop_pct` and `stale_hours`). A provider below its floor is left out of brief recommendations, helper backends and tasks bound to it for general work; the recommendation prints "13% reserved for art, resets in 5 days" and the next eligible provider. Jobs of a listed kind may still use it above the hard stop. A stale, missing or already reset reading never excludes a provider: the note says "reading is N hours old". Without the section nothing changes.
- Set per provider, in the dashboard, a percentage below which the allowance counts as low (**Low below (%)**) and the instructions that apply then (**Low-reserve instructions**: `only: art`, `not: code`, `use: PROVIDER or MODEL`, or free text printed in the recommendation and the brief). The provider row shows "low now: N % left" while the reading is below the value. A value saved here replaces the floor of `provider_quotas.reserve` for that provider. The dashboard button **Rules** is now **Limits**.
- Recommendations rank models by the verdicts of the selected project when a project registry exists, and print "N local reviews" or "using quota, too few reviews" (minimum of three judged runs).
- Mark the latest master message in a question as read or unread from the dashboard, CLI or REST API.
- Click the compaction count in the Dashboard's Context window panel to see the compaction history of the master or a sub-agent: before and after sizes, tokens dropped, trigger, duration, a chart and a table (`GET /api/v2/compactions`). Providers expose it through `compaction_events()`.
- Use `q-reply --ask` or `q-reopen` to request a decision on a user-started question and return it to the open queue.
- Index definitions in additional languages and build files with the new `readers` package. Add project readers through `code_search.readers`.
- Configure which source paths to index with inclusion and exclusion patterns. Search individual lines in lightly indexed formats.
- Use `show` to read a definition and `refs` to group a name's references through the CLI, MCP and dashboard REST API.
- Explain token totals: measured transcripts, estimated ledger rows and unassigned tokens are listed apart, with the reason why ledger rows were matched to a transcript and dropped as duplicates. The Dashboard's task-group panel (`GET /api/v2/panels/task-groups`, field `totals`), `report` and `tokens` use one matching function (`dashboard_metrics.token_totals`) and the same project and time filters.
- Show `Viewing B · Saving to A` beside the Add task and Ask master buttons when the project filter and the target project differ.
- Keep each run's results: before `agent-run` (relaunch or follow-up) clears the report and log, the selected files of the earlier run are kept as a dated run by project, job and run number. `results JOB` lists the runs and `results JOB --run N` shows one with its report. A failing launch never replaces a kept report. `results.keep_runs` (default 10) and `results.keep_days` bound the runs, also in the periodic clean-up.
- `t-trace` shows the deciding answer and the handling receipt of every question of a task once, also when the question was linked later with `t-link` or only waited on, and after an archive replay.
- `merge-copies` records one `t-check` event per test run with scope (`default` pack or `targeted`), outcome and batch id on every task of the batch; the trace reports "batch ... failed, only targeted checks rerun" and never blames one job for a failed batch.

### Changed

- `q-edit N --picture PATH` now replaces the pictures of an open question and `--add-picture PATH` adds to them (both repeatable, same checks as `q-add --picture`). The edit is one ledger event; the history keeps the old pictures, and the views, dashboard and REST show the new ones as the newest round.
- Shorten the README to an overview with the life of one job and an Engineering section. The details of briefs with working copies, provider choice, local paths in questions, model tier efforts and `q-handled` are in INSTRUCTIONS.md.
- The sample `session-master-config.json` shows the state folder, the copies block, master-only commands and check commands as `//` examples, so a copy keeps the defaults.
- The provider self-test keeps one note per provider and gap: a gap seen again refreshes the note's last-seen time or reopens the closed note, a note closes after two healthy readings, a provider without a catalogue entry is reported as unknown and its notes stay, unused providers stay quiet.
- Replace the Dashboard's decision export buttons with an opt-in checkbox that keeps one Markdown file current per topic.
- Update the dashboard's built-in and reset layout: Questions, Tasks, Context window and Providers first and large, a medium 14-day usage history, small Processes and Test and CI durations, open recent tasks and running processes only. Agent results by model, Safety refusals by agent, Test and CI durations, File locks, Processes and Self-improvement notes start hidden; a saved hidden list, also an empty one, takes precedence, and the Panels menu shows them.
- CI: actions/checkout and actions/setup-python updated to v7 (Node.js 24 runtime; Node.js 20 is deprecated on GitHub Actions).
- Python indexing uses the syntax tree and recovers declarations from incomplete files.

### Fixed

- An answer followed by a later `q-reopen` or `q-reply --ask` on the same question is no longer listed as "ANSWERED, NOT HANDLED" by `q-list`, `status-all` or the task loop; a new answer after the reopen is listed until it is handled. One shared place (`ledger._answer_records`) decides it.
- Headless Chrome of the browser tests starts with `--use-mock-keychain` and `--password-store=basic` (no macOS keychain dialog), runs in its own process group and is ended, with its `smk-browser-*` profile, when a run fails, times out or receives SIGTERM, SIGINT or SIGHUP.
- Keep commas and key-like text inside quoted JSON5 values intact.
- Every started task (in progress, review, paused or blocked after work began) shows its progress bar in the dashboard again, also when nobody typed an estimate: the estimate falls back to the median active time of similar finished tasks (same project and category, then category, then all; progress source `similar`, "est. from similar tasks"), nothing is stored. A started task at 0 % shows an empty bar with "0%", past the estimate the bar stays at 99 % and says "over the estimate", review has its own colour. `t-add --est DURATION` and `agent-add --est DURATION` set an estimate; `agent-add` prints one hint line for a linked task without one.
- The dashboard and `handover-refresh` judge a task pinned to a reserved provider by its own kind, so a task of a kind that may use the reserve is no longer shown as held back.

## 11.8.0 - 2026-12-17

### Added

- Finished jobs keep their report, brief, patches and other small result files when their work folder is removed. `results [JOB]` lists them; `results.keep_days` sets how long they stay.
- The task loop and `status-all` report answered questions that nobody has acted on.
- `brief JOB --copy [SOURCE]` prepares a project copy and writes its path into the brief. `brief.auto_copy_kinds` does this for chosen kinds of job. `brief-check` warns about missing copies and Git commands that agents may not run.
- The dashboard explains why a database shows Warn.
- Question pages open linked project files.

### Changed

- `status-all` lists only agents that need attention and counts the rest. `status-all --full` shows every report. Maintenance closes status files of agents with a recorded result and closed tasks.
- Dashboard question headings sit flush above their first question, and task references in headings and question details open the task dialog.

## 11.7.0 - 2026-12-16

### Added

- The first master claim fills in a missing `project_name` from the README heading, Git remote or project folder and prints where to edit it.
- Agent briefs require an early saved draft, and the post-tool hook reminds sub-agents that have read about 20,000 tokens without a draft edit.
- The task loop warns when the master session's latest request uses a mid- or light-tier model.
- The dashboard Providers panel shows the active master model warning on the master's provider row.
- The OpenCode row shows remaining daily OpenRouter free requests when available, independently of provider quota and ranking.

### Changed

- The background task loop logs work sweeps, periodic maintenance and routine diagnostics in its plugin log. The master inbox carries actionable task notices.
- Briefs for text work use the task instructions and prose checks. `brief-launch` checks and registers a ready brief, then prints the resolved Agent settings.
- Briefs can estimate or set a per-agent context cap, shared by the hook, dashboard and handoff.

### Fixed

- `brief-check` finds briefs written to a custom path with `brief --write`.
- The dashboard uses published model rates and recorded cache and output counts for cost estimates, aligns usage windows by request time, shows live Codex usage, and corrects elapsed time and status on task cards.

## 11.6.0 - 2026-12-16

### Added

- Set `project_name` to name the home project in the dashboard and supply its default task and question label.
- Attach pictures to an open question with `q-picture N PATH [PATH ...]`. The pictures appear in `q-show` and the dashboard without sending a notification.
- Edit the title, default, project or text of an open question with `q-edit`. The ledger records the edit and the dashboard shows the updated question under the same number.
- Open local file and folder links from dashboard question conversations. Links to scripts, executables and application bundles show their containing folder.
- The dashboard top bar selects a registered project for all 15 project-aware panels, including hidden panels. Panels remember individual overrides and the top bar shows Mixed when they differ. Both token charts, task groups and model results keep unlinked usage in All projects. SQLite shows the selected project's indexes alongside shared databases.

### Changed

- The dashboard Guard savings section shows potential token and cost savings. Dashboard JSON omits the former verified totals.
- Session statistics classify shell reads of code and documentation, kit commands, and common read-only Git commands as separate activities.

### Fixed

- Browser integration checks exercise all 15 project selectors, the global selector, and selector layout at desktop and phone widths in both themes.
- Tool result cost weight counts requests only until the next compaction. New rows identify the formula and existing rows keep their recorded weights until refreshed.
- Re-registering a finished job starts a new run. The work-folder sweep protects running agents and live workers, even when the linked task is closed.
- Dashboard task rows and dialogs show linked questions with their current state. Click a question number to open its conversation.
- The dashboard credits agent and foreground runs to tasks using registry links, run history, job prefixes and leading task numbers. Master sessions have their own `master` category. Transcript, native provider and ledger records for the same run count once.

## 11.5.0 - 2026-12-16

### Added

- Set task dependencies on questions, tasks and minimum installed kit versions with the dashboard's **After** field or `--after`.
- Review up to three labelled pictures in the dashboard. Select A, B or C and approve, or request a redo with a note.
- Group question conversations by project and topic and export their recorded decisions to Markdown, including archived decisions.
- Bookmark questions from the list or conversation, save the **Only Bookmarks** filter, and see the number of exchanges on each row.
- Messages queued during a foreground `agent-run` resume its saved session automatically after a successful exit. Messages from the same run are delivered together in send order.
- `brief` allocates or reuses a task for a job label and uses its task number in the job name. Pass an open task number or `--task N[,N]` to brief existing work.
- Generate the handover's Running, Waiting and Next sections from current project records with `handover-refresh`. Updates require the master claim.
- Review kit safety refusals by agent and test pack durations in the dashboard. Import completed GitHub Actions job durations with `ci-timings-import`.
- Register additional code folders in one local kit. Tasks, questions, agents, processes, locks, inbox posts and usage carry project IDs. Existing records default to `home`.
- Search separate code and documentation databases by project or across all projects. The dashboard filters project rows and token charts. Shared hooks check the paths being touched.
- `t-amend N "extra instructions"` appends to an open or paused task that is not started and keeps the original text. Started and closed tasks are refused. The additions show in `t-show`, `t-list` and the dashboard.
- `t-add` prints similar open tasks that are not started, with the `t-amend` command. It still adds the task.

### Changed

- The dashboard and `t-list` show **Blocked by** with links to the outstanding questions and tasks. The task loop skips dependency-blocked work without nudging the master.
- The takeover skills and templates tell the master to extend a task that is not started instead of adding a second one.

### Fixed

- Dashboard v2 saves valid view settings when stale or invalid entries are present, reports discarded paths, and cleans up the browser's layout.
- Layout changes still sync when the browser cannot hash project and model filters with Web Crypto.

## 11.4.0 - 2026-12-16

### Added
- Start a numbered conversation from the dashboard or CLI. Read replies in **Needs you**, continue the discussion or close it. Sending another message reopens a closed conversation.
- Use `q-reopen N "question"` to ask for details on a master question. History, task links and picture attachments stay available. Pending turns appear in `q-list --master`, the inbox and session hooks.
- Select a project in **Add question** or leave **Master decides** selected. Changing the project keeps the draft and notifies the master. Use `q-reply N --project NAME "response"` or `q-project N NAME` to assign a project.
- Question rows, conversations, task links and the question picker show the full project name. Long names wrap. Questions awaiting assignment show the default project and **Master decides**.
- Dashboard v2 running agent details now show a message composer, forwarding method, offline queue notice, and per-run history with explicit master receipts and failure reasons.
- Added guarded agent message REST routes and the `agent-message` CLI. Inbox commands reference ledger IDs. Native host tools can forward during a run, while one-shot jobs require an explicit follow-up after completion.
- `tests.sh` and `tests.bat` run smoke and default tests. Use `--smoke` for smoke alone or `--integration` for all three packs. Each pack reports results and elapsed time.
- The task loop reminds the master to review quiet agents that may have finished and record their result.

### Changed
- The dashboard remembers the **Blocked (question)** filter.
- The Codex quota check reports a skip when no account quota data is available.
- The dashboard checks the question revision before accepting a reply or close request.
- GitHub Actions runs the smoke pack on Ubuntu, Windows and optional macOS runners. The local integration pack covers slow, timing-sensitive and external checks.

### Fixed
- Dashboard v2 keeps the Token Usage bar chart and hourly heatmap from overlapping when the range or provider changes.
- Agent results recover provider, model and job kind where recorded and show how to add a verdict.
- The latest agent status controls completion even when notes or a report follow it.

## 11.3.2 - 2026-12-16

### Fixed
- Dashboard task and question lists refresh after CLI writes, even within the snapshot reuse interval.
- Status files with equal modification times appear in name order.
- Question numbers in "Blocked" lines and task loop notes open the question dialog.
- Searches through the REST API have their own rows in the search table (`code-search via REST API`, `doc-search via REST API`).

### Changed
- Manual integration checks cover live servers, detached processes, timing limits and long scenarios. CI uses isolated fixtures with a 2-second target per check and 8 seconds per test file.

## 11.3.1 - 2026-12-16

### Fixed
- The tests compare file content independently of the line endings of the checkout (Windows).
- The time limit test of the temp folder clean-up passes on a busy machine.

### Changed
- The test runner prints the complete output of every test, and `--summary` names each failed check.

## 11.3.0 - 2026-12-16

- Detect Devin Desktop installations and support Devin Local project hooks under the existing `windsurf` provider. Legacy Windsurf launchers and Cascade hooks remain supported.
- Project discovery ignores provider folders at and above the user home. Code and documentation indexes require `--force-root` to scan those directories.
- The task loop defaults to unlimited parallel agents. Start hints name ready tasks and identify what holds up waiting tasks, including shared file claims, machine load, disk space, provider quota and optional configured caps. The Tasks dashboard shows the project cap and current hints.
- `master.py index-use [JOB] [--json]` reports CLI and MCP searches, grep-style calls and whole-file reads by agent. `agent-done` warns after ten scans without an index search.
- The pre-tool hook suggests the matching search command once per session and index on recursive source or documentation searches. Set `index_hints` to false to disable it.
- `setup --mcp` merges project search servers for selected or detected hosts and prints manual entries for global configurations. The installer drift check closes version files after reading them.
- Code and documentation queries can read an existing index in a read-only sandbox and flag potentially stale results.
- Visible dashboard tabs check for page or server changes even with refresh off. Open dialogs and unsaved edits delay reload, and each server version can trigger one automatic reload per tab.
- The dashboard validates a stable installed kit version before restarting on its existing port. A failed check or replacement keeps the old server available and reports the cause in the header and log.

### Added
- Question rows and dialogs link to the tasks they block and preview which tasks an answer will free. When a task's final dependency clears, its linked progress block clears and the master receives an inbox notice with the recorded answers. Use `q-done N [REASON]` to close a question from the CLI.
- Open question dependencies appear as **Blocked (question)** in the dashboard and `BLOCKED (question Q<n>)` in the CLI. The Tasks panel groups and counts these waits, links to the questions, and can block a task on an existing or new question.
- `copy JOB` uses file-system clones on supported macOS and Linux volumes, reads each clone to build its merge base, and reports how many files were cloned. Ordinary copies retain the half-free-space check.
- The dashboard remembers the last port it bound and tries it before searching for a free port. It also saves view preferences in project state and uses them when browser preferences are absent.
- Dashboard token usage for GitHub Copilot CLI and OpenCode from their local SQLite stores, plus cached Copilot account allowances.
- Questions accept picture attachments and display clickable previews in the dashboard dialog.
- Per-tier reasoning effort, one-job brief overrides, and offline model availability warnings in the dashboard and maintenance health check.
- Dashboard `/api/v2/index/{code,docs}` supports JSON and CLI text queries, index status and guarded incremental updates for all or selected files.
- MCP `search_code` and `search_docs` accept the dashboard search operations and result limits, including file-specific documentation sections.
- The dashboard Context window shows session compaction counts and the time and token sizes of the latest compaction when available.
- `master.py agent-run` runs a foreground Codex job with per-project sandbox selection, a read-only git guard and per-job prompt, log and report files.
- `agent-run` prepends `templates/agent-ground-rules.md` to each brief. Set `agent_ground_rules` in `session-master-kit/session-master-config.json` to `false` or a replacement path relative to the project root or absolute. The brief template names design steps, line ranges and acceptance checks.
- `agent-run --follow-up JOB TEXT_FILE` reopens the agent record and resumes the saved Codex session with its original model, reasoning effort and sandbox. Foreground runs record observed startup metadata and append per-run statistics to `agent-runs.jsonl` in the state folder.
- A provider without a saved complexity tag uses its built-in default (Claude and Gemini: Very High) in the Rules panel and the routing notice. Choosing "(not set)" keeps the tag empty.
- Cached quota ranking for briefs, automatic helper selection and task loop start hints.
- Agent verdicts, rework counts and notes in the token ledger. The `models` command and dashboard summarize results by kind.
- Periodic maintenance proposes instruction changes in the improvement ledger and closes recovered patterns.

### Changed
- OpenCode tier defaults name free models only: DeepSeek V4.1 Flash Free (top, deep), Hy4 Flash Free (mid), Muse Ember 1.1 Free (light). Saved tiers keep precedence.
- GitHub Copilot tier defaults use `auto`, the only selection of its free plan.

### Fixed
- `master.py t-release` defaults to the project's task label for both closes and reopens. Use `--project NAME` or `--all-projects` to set the scope. An optional task number or comma-separated list limits pre-release closes and is validated before any task changes. `--dry-run` previews the closes and reopens without writing.
- Codex uses its configured model for ordinary briefs before the built-in fallback.
- Continuation briefs locate the original brief in the job work folder.
- The foreground git guard allows branch listings and current-branch queries.
- Dashboard token totals count a run found in both ledgers once, using transcript fresh tokens under the job name. Ledger-only runs remain included in usage windows.
- Dashboard prices show a dash when unavailable and `$0.00` for a known zero.
- Dashboard overview labels wrap on narrow screens.
- Maintenance removes abandoned dashboard restart folders after the configured temporary-folder retention period.
- Task group rows and the session total include usage read from GitHub Copilot and OpenCode stores, so they add up to the provider and window totals.
- Dashboard elements with a layout display class stay hidden while their condition is false.
- Search commands release SQLite handles. Copilot usage and Ollama model discovery handle an unavailable home directory.
- Opt-in host telemetry on macOS samples lifetime CPU percentage and resident memory with one bounded `ps` call per observation.

## 11.2.1 - 2026-12-15

### Fixed
- Codex model tiers use `gpt-6.3-astra` for top and deep, `gpt-6.2-sol` for mid, and `gpt-6-luna` for light. The model tiers dialog says what each tier is for. Context tuning recognizes GPT-6 model families and context windows.


## 11.2.0 - 2026-12-15

### Added
- Hook templates for Claude Code (`hooks.claude.example.json`, `hooks.claude.windows.example.json`) have a SessionStart entry for `master.py session-hook` (timeout 10).
- `install` records the SHA-256 of every shipped example plugin in the state folder (`plugin-examples.json`, not on `--dry-run`); the next install says for each differing plugin whether it equals the example of the previous install (can be copied without loss), has local edits, or is `unknown` (no record yet).
- `task-loop status` shows `starting` for 30 seconds after the loop was spawned, until its first heartbeat.
- The dashboard page title starts with the project name when it did not contain it.
- **Dashboard:** an open page reloads itself at its next refresh when the server was restarted or upgraded from outside (`server_id` in the answer of `GET /panels`); an open dialog or unsaved input delays the reload.
- **Restarted master session:** a resumed session (same session id and provider, old process proven dead) gets the master role back with a new fence token in `session-hook` or `prompt-hook`, with one line that says so. Never from a live or unknown owner, by name alone, or for a sub-agent. Tests in `tests/default/test-kit-master-election-and-write-ownership.py`.

### Changed
- The inbox button in the dashboard header reads `Inbox: N unread`.
- `master.py who` no longer writes: with no live master it prints the session that would be elected and leaves `master.json`, the fence counter and the guard file unchanged (`live_lock(record=False)`); `who --me NAME` still claims when the caller is that session. Writes, hooks and `claim` elect and record as before.
- `status` prints an unnamed elected session with its label (`UNNAMED pid N (...)`) instead of `None`, also in the `older:` lines; the stored lock is unchanged.
- `install` (and `--dry-run`) lists installed plugins that differ from the same-named file in the checkout's `examples/plugins/` (an older example or a local change, nothing is changed) with a compare command, and states what a running dashboard and task loop of the target do with the new code (self-restart from 11.1.0, otherwise the restart commands). New `installer.py --diff INSTALLED KIT`.
- Brief template: sub-agents run test suites and long commands in the foreground with a sufficient timeout or wait for the host's completion notice, never poll with sleep or leave sleep watchers, and send the final report exactly once.
- **Shorter locks:** the state guard, the ledger lock and the file-claim lease are no longer held during lookups of the calling session, `claim` and the file claims look each process up once instead of once per entry, waiting commands retry sooner, and `inbox` no longer looks the master up once per post. Tests in `tests/test-kit-lock-lease.py`.
- Shorter test runs: `tests/run-parallel.py` starts the 14 slowest files first; the Windows CI job runs every portable file inside the parallel runner (only `test-kit-windows.py --real` keeps its own step) and the runner prints `::error` / `::notice` annotations for failed files; the Linux image with procps runs only the process-table tests listed in `tests/procps-files.txt` (`TEST_KIT_ONLY_FILE`); the dashboard auto-restart and log-rotation tests wait less without dropping a check.

### Fixed
- **File claims:** a host that cannot list processes no longer drops the file claims of live sessions; a claim is pruned only when its process is proven dead.
- **Working copies:** `copy` and `merge-copies` leave out the folder of the agent status files (`tooling.status_dir`), so a status file that an agent wrote inside its copy no longer arrives in the target.
- `master.py COMMAND --help` (also `-h`) prints the help of the command, like `master.py help COMMAND`, for built-in and plugin commands; it no longer runs the command. Hook commands, `post` and a command without help entry are unchanged. `help` no longer prints a plugin command line twice.
- The first docstring line of the modules `archiver.py`, `quotes-check.py`, `todo-open.py`, `context-cap-hook.py`, `reread-guard-hook.py`, `main-context-hook.py`, `precompact_guard.py`, `session-stats.py` and `dashboard.py` no longer carries a kit version; a test checks that no module does. `master.py --help`, `dashboard.py --help` and `kit_cli.py --help` print `Session Master Kit <version>` from the `VERSION` file (function `kit_version`); the fallback of that function is `unknown` (was `10.0.0`), and `t-release` reads the version through it.
- `install` prints `hooks: complete, nothing to merge` when the hook settings of the project have every entry of the templates, instead of the merge hint.
- The `install` warning about `providers.py` names the files in `plugins/`, `tools/` and `scripts/` (`*.py`, `*.sh`, at most 10) that mention it.
- The generated takeover skill names the read-only command `file-locks` (it said `lock-files`).
- The dashboard names the project of the dashboard that holds the port when `--port` is in use; its module docstring no longer carries a version.
- Help of `task-loop-check` named a fixed 5-minute limit; the limit is `task_loop.stall_seconds`. The JSON keys `pending`, `stalled` and `unclosed` are documented in INSTRUCTIONS.md. Since 10.10.0 the default stall limit of the task loop is 20 minutes (before: 5) and `task-loop-check` has the key `unclosed`.

## 11.1.0 - 2026-12-15

### Added
- **Heavy runs across projects:** `master.py heavy run [--what TEXT] [--minutes N] [--quiet] [--wait SECONDS | --no-wait] -- COMMAND...` runs a command in a machine-wide slot (config `machine.max_heavy_runs`, default 1) with a first come, first served queue and passes its exit code on; `heavy start`, `heavy end` and `heavy list` hold, free and show slots. A slot is free when its processes are gone; a `heavy start` slot over twice its announced time may be taken. `--quiet` runs alone and stops new agent starts of other projects. New module `machine_runs.py`, files in `<state root>/machine`.
- **Live masters of all projects:** `claim` registers the master of each project, `master.py machine [--json]` lists them with their running agents and heavy runs, and `claim` and `status` print a line while a master of another project is live. Each of them gets an inbox post when a heavy run waits, starts or ends.
- **Config `machine.heavy_commands`:** the command hook blocks a matching command outside `heavy run` while another project holds a slot and names the form to use; the takeover skills and the brief template carry the rule for providers without hooks.
- **Config `machine.max_agents`:** the task loop subtracts the running agents of the other live masters from this limit (default 0 = off).
- **`SESSION_MASTER_STATE_ROOT`:** replaces `~/.cache/claude-master` as the parent of the shared folder `machine`; a session with `SESSION_MASTER_DIR` takes part only when it is set.
- **Dashboard port search:** `dashboard.py` and `kit_cli.py dashboard` without `--port` bind the first free port from 8765 (at most 100, bound directly); `--port N` binds exactly N and a taken port is one stderr line with exit code 1 (the bind is retried for 3 s, `SESSION_MASTER_DASHBOARD_BIND_WAIT`). A dashboard of the same project that already runs is announced with its URL and no second one starts; `--stop` without `--port` stops the recorded one after checking its pid. The bind is exclusive on Windows (`platform_compat.exclusive_bind`). `SESSION_MASTER_DASHBOARD_START_PORT` moves the start of the search (tests). Test `tests/test-kit-dashboard-port.py`.
- **New limit recommendations on the provider row:** the Providers panel shows a "New limits" badge (hint: models and recommended values) when a model has a recommendation that differs from the active hard limit and from the values last shown by more than `change_threshold`. Opening the Rules dialog records the shown values (`POST /providers/{id}/context-limits-seen`, state file `context-limits-seen.json`), removes the badge and keeps the models marked "New" in that dialog. API: `new_limits` on providers, `new` on `model_limits` rows. Test `tests/test-kit-limits-seen.py`.
- **Agents belong to tasks:** an agent without `--task` is linked from the `t<N>-` prefix of its job name or `T<N>` in the Agent description (existing tasks only); the `agent-done` kind defaults to the brief's `--kind`, else the task's category. Agents without a link are marked `[unassigned]` in `procs`/`status-all` and counted with their token share in `tokens` and `report`; the Agent hook prints one hint line, nothing is blocked. `agent-done AGENT --task N` links a finished agent later (ledger row and task tokens). Test `tests/test-kit-agent-tasks.py`.
- **Agent handoff at the context limit:** the context-cap hook asks a sub-agent above its limit to finish, or to write the finished steps, changed files, open steps and running processes to its status file and end it with `STATUS: HANDOFF`. The registry, `procs`, `status-all`, `proc-wait` and the dashboard show HANDOFF (not done, not failed); the task, work folder and copy stay, and the task loop asks for the successor. `master.py brief JOB --continue` writes its short brief. The default limit is 200000 tokens (was 150000; at most 50000 below a known smaller model window), with limits per model in `context_cap.by_model`. Test `tests/test-kit-agent-handoff.py`.
- **Estimate accuracy:** `master.py report --by estimates` lists per category and size band the number of finished tasks, median planned (first estimate), median actual and ratio ("too few data" below 5 tasks); `t-est` and the dashboard task card show an expected duration from the median ratio of similar tasks (same category and size, else category, else all; at least 5 tasks) and name the number of tasks. Test `tests/test-kit-estimates.py`.
- **`master.py t-trace N [--md|--json]`:** the whole stored history of one task in time order: request, state changes, questions with answers, agents (model, time, tokens, status file and its last line), changed files, checks, push and release. Missing links are named, never invented; archived ledger, registry and status files are read too. `merge-copies` and `t-release` now record the task number (events `merge` with the changed paths, `release` with push hash and kit version). API v2: `GET /tasks/{id}` carries `trace`; the task dialog has a folded History part.
- **Weekly report extended (`master.py report`):** the overview gains a `question wait` line (median and longest time from question asked to answered for ALL answered questions, plus the still open ones; the existing author-wait number counts only blocking questions) and `waste` lines (files read again, largest single outputs, agents with the highest peak context, each with tokens and a hint). Model rows are normalised: `<synthetic>` is dropped and an alias such as `opus` joins its full model id. `--md` now writes every overview line.
- **Short `t-list`:** paused, post-release and pre-release tasks are grouped by their reason in one line (`[PAUSED: reason] 3: T1 title; T2 title; ...`); runnable, running and blocked tasks keep one line each. `t-list --flat` (and `tasks-list --flat`) prints one line per task as before, `--full` prints every field.
- **Tasks that wait for a question or another task:** `t-block N --on Q416[,T271...] [NOTE]` shows the task as `BLOCKED: waits for Q416: NOTE` (tasks view, `t-list`, dashboard) and keeps the task loop and `t-progress --next` from offering it. The state is derived from the numbers: the task is free when every question is answered and every task is closed or DONE, PRE-RELEASE, and blocked again when one is reopened. `q-answer`, `t-done` and `t-prerelease` print the freed tasks; `t-resume N` ends the wait. Unknown numbers, the task itself and circles are refused. API v2: `waits_for` on every task.
- **Dashboard dialogs and messages:** open questions have an Answer button; the question dialog shows options and the answer box before a folded details part; the task dialog shows the description first and folds ledger fields, history and the command line without repeated facts; Restart, Shutdown and the theme switch moved into a Menu; Restart, Shutdown, Reopen, Reset layout and Load default rules ask in the page's own dialog; equal messages merge with a count, errors stay until closed and appear at the bottom, an offline bar shows the age of the data; Edit shows the current estimate, Close names the task or question, the quota reset uses a date and time picker sent with the browser's UTC offset.
- **`master.py start-load [--agents] [--days N]`** also prints the measured base context (first request) per provider and model from the statistics ledger, the not itemised rest, and hints backed by numbers (large file, text present twice, loaded file read again by most agents); providers without recorded transcripts print "not available".
- **Parallel test suite:** `tests/run-parallel.py` runs every Python test file of `tests/test-kit.sh` in its own sandbox (kit copy, state, home and temp folder, 600 s limit per file, deleted afterwards also after a failure or Ctrl-C). `tests/test-kit.sh` starts it by default (workers = CPU count, at most 6) and keeps its output, PASS/FAIL numbering and exit codes; `--jobs N` sets the workers, `--jobs 1` runs the old serial order. The temp folder of a serial run is removed with the run, too. The Windows job runs the portable test files through `run-parallel.py --windows`.
- **Script `tasks-list` (`.sh`, `.bat`):** prints the current tasks of a project (`master.py t-list`); options `--all`, `--full`, `--paused`, `--project LABEL`, `--only-provider PROVIDER`.
- **Gemini provider tests:** `tests/test-kit-provider-gemini.py` (78 checks, no network, no real CLI) covers `providers/gemini.py`: `agy` lookup, usage JSON parsing and its cache (TTL, error cache, expired resets, cache-only mode), the Antigravity log scan, session discovery, hook payload normalisation and answers, queued nudges and both transcript formats. Line coverage of the module rises from 85.4 % to 99 % (limit stays 85 %).
- **Dashboard inbox dialog:** `inbox unread N` in the context panel is an underlined button that opens a dialog with all posts (filter All / Unread / Read with counts, newest first, number, time, sender, unread/read badge, text as plain text, `Showing N of M` + `Show more`); the number of messages shown (10 to 500, default 50) is a saved setting in the dialog and in the panel options. New read-only `GET /api/v2/inbox?filter=&limit=` (never moves the read cursor).
- **Tier question at claim:** `master.py claim` adds one question per enabled provider with tiers that have no usable model (name unset or not in the provider's model list), with a recommended model per tier; no repeat while open or after an answer for the same tier set. New `providers.tier_gaps`.
- **Clean-up of finished agents' folders:** `master.py sweep-work [--dry-run] [--grace-hours H]` and one decision function remove the work folder and the project copy of a finished agent at `agent-done`, when the task loop first sees the agent finished, and in a periodic sweep of the master's task loop (config `work_sweep`: `enabled`, `interval_hours` 24, `grace_hours` 24). Kept: unfinished agents, keep-list jobs, open linked tasks, unmerged or conflicting copies, folders holding a kept copy, folders with a registered process, recent changes after completion, unknown folders and symlinks. A sweep that removed something posts one line to the master inbox. `remove_work_dir` takes an optional `root`. `agent-done` no longer only reports the kept work folder.
- **PAUSED (POST-RELEASE) task state:** `t-postrelease N [NOTE]` pauses an open task until the next release of its project is completed. The task stays open with `- Status: PAUSED (POST-RELEASE): NOTE`, is skipped wherever a paused task is skipped (task loop, `t-progress --next`, dashboard activity views) and `t-resume N` reopens it by hand. `t-release [--project NAME]` reopens every PAUSED (POST-RELEASE) task of that scope after it closed the pre-release tasks (also when none existed) and prints the reopened numbers. The dashboard shows the state as "Paused (post-release)", resumable and hidden with "hide paused". A ledger without the new event loads as before.
- **Periodic maintenance:** the master's task loop runs the parts `hooks`, `archive`, `logs`, `temp`, `stale` and `health` once per interval and after a new claim; `master.py maintenance [--dry-run] [--part NAME[,NAME]]` runs them by hand (config `maintenance`). `hooks` warns, also in `status` and `claim`, when the master session works but its prompt and post hooks leave no heartbeat (new `Provider.hook_calls_since`); `archive` runs `archive-state` for inbox, statistics and registry; `health` checks ledger, databases, state folder and disk space, rebuilds a damaged code or docs search index and starts a dead or stuck index watcher again, unless it was stopped with `index-watch.py stop` (new option `stop --restart`). `archive-state` keeps the registry entry of an agent whose work folder or project copy still exists, so that `sweep-work` can still remove it.
- The background task loop restarts itself when kit files changed since it started (size and modification time of `VERSION` and `*.py`), after they stay unchanged for one more cycle; a stopped loop stays stopped.
- **Tasks bound to one provider:** `t-add --only-provider P` and `t-set N --only-provider P|none` bind a task to a single provider; `t-list --only-provider P` filters by it and `t-provider-check --provider P N[,N]` tests it. The binding is a ledger field (`only_provider`, a `- Only provider:` line in the tasks view), separate from the preferred provider/model override of the dashboard; a contradicting pair is refused. `brief --task N`, the Agent brief hook, the task loop, `t-progress --next` and the dashboard Start action refuse or skip every other provider.
- **Derived BLOCKED state:** a bound task is blocked while its provider is unknown, not allowed for sessions and agents, disabled, not installed or out of quota (`provider_quota.provider_usable`, local snapshots only; missing quota data does not block). It runs again by itself when the provider is usable. `t-list`, the dashboard (state `blocked`, badge, reason) and the refusals show the reason; a state set by the user is not overwritten.
- **Dashboard:** "Only this provider" field in the Add task and Edit dialogs (the existing provider field is now labelled "Preferred provider"), a badge and the block reason on the task, a filter by provider in the task list. API v2: `only_provider` in `POST /tasks` and `PATCH /tasks/{id}`; `only_provider` and `only_provider_blocked` on every task item.
- Test `tests/test-kit-only-provider.py`.
- **Dashboard tag hints:** every tag (task state and priority, provider, model, quality, complexity, agent, process, note, message and database tags, kit version) explains its meaning on mouse-over, for example `Pre-release`: the work is finished and waits for the next release. Test `tests/test-kit-dashboard-hints.py`.
- **Maintenance of files:** `maintenance_files.py` rotates the kit's log files above `log_max_mb` (compressed, `log_keep` generations), removes this project's temp folders of the kit's tools after `temp_days` and state folders of vanished projects after `state_days`, removes leases, locks and pid records of ended processes, and names agents and kit processes without an owner. Test `tests/test-kit-maintenance-files.py`.
- **Module `state_files.py`:** one implementation of reading, replacing, updating and appending state files (JSON, JSONL), loaded with `platform_compat.state_files()`. Test `tests/test-kit-state-files.py`.
- **Dashboard overview strip:** one row under the header with the open questions, blocked tasks, running tasks, running agents, lowest provider quota and unread inbox messages; each opens its panel or the inbox. The browser tab shows open questions + blocked tasks, for example `(3) orders-service`. A task that waits only for its provider or for another task is not counted (API: `blocked_by_provider`).
- **Dashboard task search and state filter:** a search box (number, title, project, category, note, agent) and the buttons Active, Waiting, Paused, Pre-release and All with counts. Active is the default; a line says how many tasks are hidden and why, with **Show all**. They combine with the project and provider filters and replace "Hide paused"; a browser that stored it switched off starts with All.
- **Hard rules by kind of job:** a rule or heading of the hard-rules file may carry a tag, `[for: art, board]` (kinds = `task_categories`); `master.py rules [--kind K[,K]] [--list]` prints the rules for these kinds word for word and names the ones left out, and `brief --kind K[,K]` puts that command into the brief. Untagged rules and doubtful tags go to every agent; a file without tags and a brief without `--kind` work as before. The Agent brief hook accepts both forms. Test `tests/test-kit-rules-per-type.py`.
- **Install self-test and rollback:** `master.py install PROJECT` keeps the replaced kit files as one previous version in the state folder, tests the installed kit in a temporary project (modules, commands, hooks) and puts the previous version back when the copy or a check fails. New options `--rollback` and `--no-self-test`, exit codes 1 (previous version is back) and 3 (incomplete); a running dashboard and task loop wait until the install is complete. Test `tests/test-kit-install-rollback.py`.
- **Lock gaps closed:** `write-log.jsonl` is appended and cut under its lock (a hook that misses the lock skips the record); `after-demo` ids are numbered above every id in the queue and the done list, the counter file is written atomically; `sync_status_done` releases the file claims of agents already marked done; `lock_best_effort` waits at most 30 s; `forward_done_reports` sets `reported` after the post and retries a post that did not finish; unused `append_locked` / `close_locked` removed.
- **Fewer conflicts by hand in `merge-copies`:** config `copies.keep_both` (default `["CHANGELOG*"]`) lists files that always keep the additions of both sides, with equal entries and headings once; `--keep-both` also merges lines into which the sides only inserted words; every conflict is printed with file, line and the ours / base / theirs lines. New `copy-refresh JOB` brings the target's newer state into an open copy and makes it the copy's base; `copies --overlap` lists the files changed in more than one open copy. Test `tests/test-kit-copies-refresh.py`.

- **Projects of the same folder name:** `claim` and `install` record the owner of the default state folder in `project.json`; a second project of that name uses `~/.cache/claude-master/<name>-<hash>/`, so lock, inbox and process list are separate. Existing folders stay in place, a moved project takes its folder over, and a shared `state_dir` gives a warning. `SESSION_MASTER_STATE_ROOT` replaces the root. Test `tests/test-kit-project-identity.py`.
- **Worktree warning:** `claim` in a git worktree names the main checkout, which has its own lock and inbox.
- **Busy rules:** `"scope": "machine"` in a `tooling.busy` rule counts the processes of every project.
- **Upgrade checks in the integration tests:** `tests/integration/check_upgrade.py` upgrades projects from released versions (git tags 9.10.2, 10.0.0, 10.8.1, 10.10.0 and the newest one) and checks tasks, questions, plugin, configuration, takeover skills and `--rollback`; `SMK_GIT_REPO` names a checkout with the tags.
- **Easier upgrades:** `install` lists the hook entries of the templates that the project's settings do not have and the command that merges them. `INSTRUCTIONS.md` is installed with the kit and is no longer offered to `--prune`. Deleted takeover skills stay deleted, and the config key `takeover_skills` limits them to the listed providers. The "CONTEXT CAP hook NOT installed" line names the setting that switches it off.

### Changed
- **Temp folders** of the kit's tools are named `smk-<project id>-<purpose>-XXXXXXXX`, and the maintenance removes only those of its own project.
- **Processes of other projects:** live signs of an agent, `tooling.busy` rules, the index watcher, `session-procs.py` and the master election ignore processes that belong to another project; `session-procs.py` names the working folder of a process whose owner is not known.
- **Test runners:** one temp folder per run (`smkt-<hash>-XXXXXXXX`) holds every file of the tests; it is removed at the end, and the next run of the same checkout removes the folder of a run that was killed.
- **Project of a new task:** the Add Task dialog, `POST /tasks` and the `tasks-add` script store a task without a project as `(master decides)`; the dashboard shows it under every project filter, `t-list --unassigned` lists it, and an inbox post asks the master to set the project.
- The folder `bench/` is now `benchmark/`; the variable `SESSION_MASTER_BENCH_DIR` keeps its name.
- **State file locks:** a command that does not get the lock of a JSON state file, the ledger or the session statistics within 30 s ends with an error instead of writing without the lock; a hook waits 2 s and goes on without writing.
- **Dashboard panel order:** Context window, Open questions, Open tasks and Processes come first, charts and statistics below. A panel order saved in the browser stays; **Panels**, **Reset layout** applies the new one.
- **Dashboard task rows** take less height: Prioritize, Edit and Close are in the `⋯` menu, the progress bar is shown only when there is progress, and the note is cut to one line (full text on mouse-over).
- **Dashboard processes:** running ones first; finished ones are folded under `Finished (N)`.
- **Task state labels on the dashboard:** `idle` reads `Not started`, `prerelease` reads `Done (pre-release)`.
- **Dashboard loading order:** tasks, questions, context, processes and file locks come in their own request before the statistics, also while the statistics are collected for the first time. A failed statistics request keeps these panels current and shows its error text; only a missing answer counts as offline. A panel without data says `Loading…`.
- **Dashboard Providers panel:** a provider that is switched off takes one line, the quota is written once, and thresholds, default rules and delegation instructions are in a folded Settings part. `Installed` / `Not installed` replace `Available` / `Not Detected`.
- **Dashboard on a phone (up to 576 px):** one-line header with a button for its controls, panels as tall as their content, table rows stacked with their column names; a swipe over a panel header scrolls, a long press drags.
- **Dashboard keyboard and screen reader:** a dialog starts in its first field (not on touch screens) and gives the focus back when it closes; agent and database rows open by keyboard; dialogs, fields, progress bars and charts have names.
- **Dashboard wording:** time left until a quota reset (`resets in 2 d 19 h`, date and time in the tooltip), `All time` above the cost figures, `tokens` in Activities, `claim no. N` instead of `fence N`, `Large requests without cache` instead of `Cold-cache spikes`, `from the time estimate` instead of `Estimate-Derived`.
- **Scripts `add-task.sh` / `add-task.bat` are now `tasks-add.sh` / `tasks-add.bat`** (`kit_cli.py tasks-add`); the options are the same.
- **Add Task and Edit dialogs:** the project is chosen from a list of the current projects; `New project…` opens a field for another name.
- **Dashboard panel titles:** the two token charts are named `Token Usage 1` and `Token Usage 2`.
- **Dashboard header:** the label `Session Master Kit — project` is plain text; the badge reads `kit VERSION`, then a link to the repository address (label = the address, new tab), then the time.
- **Dashboard self-restart:** the running dashboard replaces itself on the same port, with the same arguments, when the size or modification time of `VERSION` or any kit `*.py` changed and stayed unchanged for one more check (5 s). The new code must pass `dashboard.py --json` first; a failure is logged and the old server keeps serving. `SESSION_MASTER_DASHBOARD_AUTO_RESTART=0` switches it off. Test `tests/test-kit-dashboard-autorestart.py`.
- **Compiled-code cache:** new module `kit_loader.py` loads every kit module and plugin by path and keeps the compiled code in `session-master-kit/.state/pycache/` (own ignore file, emptied by `install`), so hooks and commands no longer compile their source at every start: a start takes about half the time. The cache is checked against a hash of the source text, so a changed file takes effect at once; a damaged cache file or an unwritable folder means compiling as before. `copy` and `merge-copies` leave the folder out. It replaces the per-file `platform_compat` loaders. Test `tests/test-kit-compiled-cache.py`.

### Fixed
- **Session id of a nested session:** `env_session_ids` with a known provider reads only that provider's session id variables (a Codex session started from a Claude session no longer stores the Claude id; `lock-files` passes the session's provider). An unknown provider keeps the first-variable rule.
- **Claude settings file written by parallel writers:** `apply_compact_windows` holds the settings file's lock from read to write and compares the bytes again before the replace (retried up to 5 times), so concurrent updates of different models are all kept.
- **Sessions of nested or look-alike projects:** Codex sessions count for a project by `session_meta.payload.cwd` (the project or a folder inside it, the deepest known kit project wins); Gemini CLI sessions in a folder named by a 64-digit hash count only for the project with that hash; Claude transcripts in a shared encoded folder (`app-b`, `app_b`, `app/b`) are filtered by their first `cwd`. A session without such data counts only when it names this project and no other known project (the owner files `project.json` of the default state folders). The project-mention cache key is now `v4`. Test `tests/default/test-kit-session-and-project-isolation.py`.
- **Guard hook during an install:** a hook run that fails while `install_pending()` is repeated (0.3 s apart, at most 10 runs) before it fails open.
- **`auto_compact.claude_settings`:** a leading `~` is expanded to the home folder.
- **Keep-awake:** the record holds the start time of the process, so `caffeine stop` and the `keep_awake` plugin never end another process that got the same process id; parallel starts of the plugin leave one process.
- **Configured `state_dir`:** a kit started from a folder with another name reads the configuration of its project; it no longer creates a folder below `~/.cache/claude-master`.
- **`install PROJECT --rollback`:** it also restores the generated takeover skills of the previous version, and no longer ends with an error when the installed kit itself rolls back to a version without `state_files.py`.
- **Takeover skills:** they name the command form to use (written out, or a shell function); a shell variable that holds the whole command fails in zsh. The `Generated by session-master-kit` line of a skill file names the kit version that wrote it; `install` also refreshes files with the older line.
- **Questions and tasks files with CRLF line ends** are read like files with LF: `ledger-import` imports them, the lists show their entries, and a regenerated view no longer repeats the old file above the new one.
- **Ledger times:** the UTC offset of a timestamp is used; before, it was read as local time, so a time written in another zone was off by the difference.
- **Process table on Windows:** it is read through the Win32 API (a few milliseconds) instead of PowerShell (1-2 seconds), so hooks and commands are faster and `claim` and ledger writes hold the guard lock only briefly. PowerShell is no longer needed. The start time of a process that began after the last listing is no longer recorded as empty.
- **Ended processes on Windows** are recognised at once: a lock whose owner process was killed is free immediately instead of after the next process listing.
- **Helper model lock:** the holder's token is random; two tokens made within one clock tick (about 16 ms on Windows) were equal, so an expired holder could remove the lock of the next one.
- **Log lines of parallel processes:** `sqlite-metrics.jsonl`, `helper-llm.jsonl`, `plugin-errors.jsonl` and the `plugin_command_log` file are written under the lock of the file; on Windows parallel appends lost lines.
- **doc-search.py on Windows:** paths are stored with `/`, so `toc` and `section` find their files; rows with `\` are replaced by the next `index`. **code-search.py** prints UTF-8, so a result with a character outside the console code page no longer ends with an error; **statusline.py** reads and prints UTF-8.
- **End of an agent (`agent-done`):** the token-ledger row is appended under the registry lock with `state_files.append_jsonl`; a repeated `agent-done` with a token count no longer adds a second row; an orphaned agent that resumes and finishes gets a new end time (correct duration, announced by `proc-wait`). Tests in `tests/test-kit-agent-tasks.py`.
- **`merge-copies`:** permission bits changed only in the target are kept when the copy changed the content of the same file; `--keep-both` keeps CRLF line endings, and a missing final newline alone is no conflict.
- **Agent kinds and briefs:** a category is found only at the start of a word of the agent kind (`build` is no longer `ui`, `latest` no longer `test`); `master.py brief` names the configured `hard_rules_file` instead of `docs/hard-rules.md`, so the brief hook accepts it.
- **State and lock bugs:** the guard lock has a time limit on macOS and Linux too (command 30 s, then an error; hook 2 s, then no write); a lost or damaged `master-fence.token` never leads to a fence token that was used before; `improvements`, the activity log and the model-quality store keep working with damaged or cut lines; `archive-state` keeps damaged inbox lines unchanged in `archive/damaged-inbox-lines.jsonl`; stalled-agent and close-status hints are not repeated after a missed lock; a failed install leaves no temp file; `dashboard --stop` finds a dashboard started by hand; maintenance limits the output files of plugin commands; all test temp folders have a kit prefix. Test `tests/default/test-kit-lock-timeouts-fences-and-damaged-records.py`.
- **Task loop:** the "all N slots busy" notice is no longer posted to the master inbox, where the unread post blocked the Stop hook; it still appears in the prompt context.
- **Dashboard provider switch:** a refused switch-off of the only enabled provider is put back to its real state.
- **Dashboard 24 h / 7 d token numbers:** a run counts in every window its span `[start, start + duration]` overlaps (before: only when it started inside the window), in the agent table, the task-group table and the Efficiency window rows; the column and row headers say so in a tooltip. `report_data(lo, hi, overlap=False)` takes the new option; `master.py report` is unchanged.
- **Dashboard session start** (context panel, sub-agent rows and dialog) is shown in the browser's local time instead of UTC.
- **Dashboard panel options:** "Rows shown" is offered only for the panels that use it.
- **Dashboard at 390 px:** no panel or dialog grows sideways; plain tables scroll inside their own box, tables with a sticky header wrap their text, and dialogs with a row layout no longer extend past the dialog frame.
- **Dashboard task dialog:** the progress bar has the colour of the task list and the percentage beside it (`GET /api/v2/tasks/{id}` adds `view`).
- **Dashboard question dialog:** the field list is aligned with the text above; the answer box names options only when the question has some.
- **Dashboard database status:** `warn` is yellow, `error` red, `ok` green, spelled the same in the list and the dialog.
- **Dashboard light scheme:** the repository link in the header has a contrast of at least 4.5.
- **`t-est --state paused`** prints a note that the progress state is stored as `blocked` and that `t-pause N` pauses the task.
- **Progress bar of pre-release tasks:** a `DONE, PRE-RELEASE` task shows 100 % also when no progress was ever reported for it.
- **Kit folder:** the status line, `install`, `report` and `build-stale.py` no longer leave a `__pycache__` folder in the kit folder.
- **Antigravity hook input:** a `tool_input` that is no object or an `invocationNum` that is no number no longer stops the hook with an error.
- **Task buttons follow the task's state:** one table in the v2 API decides which actions an open task allows (`actions` in the task data); the list, the dialog and `POST /tasks/{id}/{action}` use it, and a refused action answers 409. No start for pre-release, post-release, review, finished and provider-blocked tasks, no pause or prioritize for finished ones.
- **Pause and resume from the dashboard** are posted to the master's inbox; a pause stops the clock of a running task and keeps its progress; a pre-release task is never editable.
- **Progress database:** `upsert_task_progress` reads the row inside its `BEGIN IMMEDIATE` transaction (two parallel `t-est` calls no longer overwrite each other's columns); the schema upgrade of an old database checks and alters inside one write transaction (no `duplicate column name` for the second opener).
- **State files:** `providers.locked_json_update` keeps an unreadable file aside as `<file>.damaged-<time>` before writing the new state, and `providers.keep_damaged` is available to other writers. Task priority overrides, task model overrides and provider quota overrides are written through it (locked read-modify-write, no lost entries); the general settings save runs under a file lock, keeps a damaged settings file aside and reports it as `warning`.
- **Damaged state files:** a damaged JSON state file (process registry, file locks, after-demo queue, feedback ledger, tuned limits, provider self-test, hook stamps, files of the `task_progress` plugin) is copied to `<file>.corrupt-<time>` before it is overwritten, and one that cannot be read is not overwritten. Rewrites of the session statistics keep damaged lines, and the archiver takes the same lock as `session-stats.py`. An append after a cut last line starts on a new line. One invalid UTF-8 byte no longer stops the readers of the context tuning, provider self-test and model quality logs. A text with a Unicode line separator no longer makes the archiver drop its row.
- **Provider quota override:** saving or clearing reports a failed write instead of success.
- **Provider quota override:** an unreadable `resets_at` is refused instead of stored with no expiry.
- **Dashboard API v2:** a panel whose data raises gets its own error entry in `/panels` (the other panels still answer); any other unexpected exception answers `500` with a JSON error instead of closing the connection; a read that started before a write no longer keeps its stale snapshot in the memo.
- **Dashboard page:** the offline badge shows the API error message; a failed `/meta` load is retried every 5 s; the server's `refresh_seconds` applies when the browser has no saved interval; an older `/panels` answer never replaces a newer one.
- **Dashboard data:** the history of every task keeps its newest 20 rows (the 200-row cut over all tasks gave old tasks no history and a wrong start time); a torn line in `master-improvement-ledger.jsonl` or in the activity log is skipped instead of emptying the panel or log; the Start and Add task answers list failed side steps (`warnings`: ledger status, importance and triage note, model override).
- **Plugins:** the provider self-test appends under the lock of the `master_notes` plugin (one lock for both writers of the improvement ledger, no duplicate `MI-` ids); `improvements show` prints the `observation` field; `handover-start` uses `api.project_dir` and reports a file scan cut at 20000 files.
- Test `tests/default/test-kit-dash-settings-panel-errors-and-snapshots.py`.
- **code-search.py:** a dangling link or a file deleted during the walk is skipped instead of aborting the index run; `outline FILE.py` lists the symbols of a source file; `outline .github/x.yml` keeps the leading dot (only a `./` prefix is removed).
- **doc-search.py:** `index` takes the write transaction before it reads the old rows, so two parallel runs no longer damage the full-text table; a plain `index` keeps the globs of the last explicit `--glob` run (the background watcher no longer drops those files); `index --default-globs` returns to the configured globs.
- **keep_awake plugin:** a stored pid is signalled only when its command line is a keep-awake process of the kit (`platform_compat.pid_is_keepawake`); the macOS keep-awake child carries the marker.
- **helper_llm.py:** the `helper index` lock of a killed holder is taken over at once (the pid in the lock file is checked) instead of after its expiry of up to 24 hours.
- **session-stats.py:** `summary` and `agent-tokens` skip `archive_rollup` rows (no `KeyError` after `archive-state --only stats`); `upsert` (so `backfill` and `brief`) does not record again transcripts whose rows were archived; `summary --days` cuts in UTC like the stored start times. Claude transcripts: `<synthetic>` records are no requests and never become the session's model.
- **host_telemetry plugin:** the store is the kit state folder given by the plugin API, not a second parse of the configuration file (a comment in that file moved the store).
- **cloud_guard plugin:** also matches commands after a single `&`, `{`, `!`, `then`, `do`, `else` and `timeout N`; `kubectl delete|apply|create|replace|patch|scale|drain|rollout` is a default pattern.
- **rag_index plugin:** the watcher is checked by reading its pid file, with no Python process started per prompt.
- **index-watch.py:** `start` checks and spawns under one lock and records the new pid at once, so two starts run one watcher.
- **model_quality.py:** `qwen3:8b` is one model name (a size tag after a colon, left side no provider id); the command line applies `model_quality.file`.
- **providers:** the transcript sort of the gemini and gpt providers no longer fails on a vanished file (`platform_compat.safe_mtime`); the gpt provider finds `codex` in the package manager folders like gemini finds `agy`; a configuration file that cannot be parsed prints one warning on stderr.
- **Test suite:** `test-kit-build-stale-quotes-statusline-and-cli.py` no longer leaves an orphaned `sleep` holding the output pipe (the step took about 62 s); `test-kit-shared-model-tiers-and-provider-paths.py` runs in the suite; the suite fails when a `tests/test-kit-*.py` file is not listed (`test-kit-fixture.py` is the one helper). New `tests/default/test-kit-search-index-plugins-and-session-stats.py`.
- **File claims of agents in one session:** `lock-files` refuses a path held by another owner even in the same session and process; the PreToolUse hook compares the sub-agent id of the hook input (`Provider.hook_agent_id`, `providers.hook_agent_id`) with the claim owner (agent id or registered job name). The session itself, with no agent id, and an owner re-locking its own file still pass. Claim paths accept backslashes.
- **`archive`:** a RUNNING agent is refused unless `--force`; a work folder of a job on the keep list is kept (`work dir kept (keep-list: ...)`).
- **Inbox:** `post` counts the posts as bytes, so one invalid UTF-8 byte no longer fails it after the post is stored (the report forwarder re-posted on every prompt); `inbox` looks up the session process once instead of once per post.
- **After-demo watcher:** a command cleared from the queue while the watcher waited is not run; an entry marked `started` is not run again by a later watcher; `_watcher_running` checks the recorded pid and start time (`after-demo-watcher.pid.json`) instead of probing the lock.
- **Agent finished step:** `agent-done`, the status-file check, `proc-wait` and `archive` share `finish_agent(job, reason)`, which is safe to call twice: it updates the registry entry, releases the file claims under the job name and the agent id, and sends the `agent_done` plugin event once per agent (registry marker `finished`; new payload field `reason`; one more event with `update` when `agent-done` brings the first token count). An ORPHANED agent loses its claims but sends no event; `agent-done` or a final STATUS line closes it. The status-file close releases the agent's file claims and `agent-done` afterwards books the time from registration to that close; `proc-wait` announces an agent closed through its status file once, also when `status-all` noticed it first (`announced` marker, last 6 hours); `proc-wait PID` of a live unregistered pid waits instead of printing "nothing to watch".
- **Token lookup:** `session-stats.py agent-tokens tN` matches the task number as a whole (`t1` no longer matches `t14-...`).
- **Protected files:** the hook compares normalised absolute paths (`platform_compat.path_key`: separators, `.`/`..`, doubled separators, case as the platform decides) instead of `endswith`; `writes_protected` resolves words and a leading `cd DIR` the same way and counts `cp` / `mv` only with the file as destination.
- **`agent-done`:** unknown options exit 2 without a change; an agent that is not in the registry prints a warning.
- **`brief`:** `--write` of an existing file, a missing `--repo` folder and a missing `--continues` status file exit before the work folder and the model-reason event are created.
- **`close-status`:** accepts only files inside the status folder.
- **Duplicate-read guard:** counts reads per sub-agent, not per session.
- **Tolerant JSONL reading:** `ledger.read_jsonl` decodes and parses every line on its own, so an invalid UTF-8 byte or invalid JSON skips only that line. The ledger events (`t-list`, `t-add`, `report`), the token ledger (`tokens`, `report`) and the unlinked-agent count use it.
- **`archive-state` keeps damaged ledger lines:** lines that are not valid events are written back unchanged after the kept events (`ledger.ledger_damaged_lines`).
- **Question and answer text in the views:** continuation lines are indented, so a line such as `- Answer: x` inside a question or an answer is no longer read back as a field.
- **Ledger view hashes** are stored next to the ledger (`<ledger>.views.json`), so two state folders on one project give no false "edited by hand" warning and do not overwrite `.hand-edit.bak`.
- **Ledger lock:** threads of one process take the lock one at a time (`threading.RLock`); an event with a non-numeric id no longer stops the id assignment of new items.
- **`model_quality` loaded without bytecode** by the ledger and the main-context hook; no `__pycache__` in the kit folder.
- **`merge-copies`:** a copy recorded as `conflict` or `tests-failed` whose changes are no longer in the (reverted) target is applied again; markers quoted in a file's base are not counted as unresolved conflicts when the recorded conflict files are re-checked.
- **`dashboard --stop`** stops the pid of the pid file only when its command line is a dashboard; otherwise the stale pid file is removed.
- **Feedback ledger:** `save` merges the fields this command changed into the file as it is on disk (under the file lock), so parallel commands keep each other's changes; the verify command is split into an argument list and runs without a shell (`{files}` becomes one argument per item).
- **Write gate:** backslash paths count as `/`, a `cd`/`pushd` into a gated folder counts, and only a command that runs the install script (not one that mentions it) is let through.
- **Hook merge on update:** the kit's own hook with a changed command line (same script and arguments) is updated in place instead of added a second time; hooks of the user are never touched.
- **Context tuning:** one model name under two providers keeps both entries (the second is stored as `provider/model`).
- **Hooks and scripts:** a non-numeric `MAIN_CONTEXT_SOFT` / `MAIN_CONTEXT_HARD` falls back to the limit from the configuration; the unread-inbox notice decodes with `errors="replace"`; `session-procs.py` hides only MCP server scripts by whole script name; `todo-open.py`, `quotes-check.py`, `build-stale.py` and `feedback-ledger.py` write UTF-8 to a cp1252 console and `todo-open.py --file` without a value is a usage error.
- **Cleanup:** removed the export entry of a missing function and an unused import.
- **Help:** `help CMD` has an entry for every built-in command (added: `archive-state`, `after-demo-watch`, `caffeine`, `dashboard`, `event-hook`, `fence`, `file-locks`, `lock-files`, `session-hook`, `unlock-files`).

## 11.0.0 - 2026-12-15

This is a major version because the original dashboard page, its API routes and the offline HTML export are removed. The new dashboard is a single page at `/v2/dashboard` on a versioned REST API (`/api/v2`) with drag-to-reorder panels, a dark/light mode and a phone layout. Claude plan allowance now comes from the status line, provider code lives in the `providers/` package, and the compaction point moved after the hard context limit.

### Added
- **New dashboard page:** `/v2/dashboard` (`/`, `/index.html` and `/v2` redirect to it with 302) is built on CDN libraries (Tabler/Bootstrap 5, Alpine.js, ECharts, SortableJS; pinned versions with `sha384` integrity; a notice when they cannot load). It has drag-to-reorder panels, per-panel options and hiding (kept in the browser), modal dialogs, progress bars, charts, a phone layout and a dark/light mode that follows the system setting, with a toggle.
- **Panel grid:** every dashboard panel has a fixed height, chosen under its gear (Small, Medium, Large, Extra large), and scrolls inside. The heights are multiples of one grid row, so panels stack without gaps in both columns; the charts fill the height of their panel.
- **REST API `/api/v2`** (`dashboard_api_v2.py`, reference `DASHBOARD-API.md`): one JSON envelope, `ETag` / `If-None-Match` on every read, per-panel reads plus an aggregate read that returns only the changed panels, HTTP verbs and status codes for actions. Providers are listed from the provider registry. Contract test `tests/test-kit-dashboard-v2.py`.
- **Sub-agent rows** show the agent's tasks, tokens, current and peak context size, and the work folder with its size. **Completed tasks** show project, start, completion and total time.
- **Recommended context limits in the provider Rules dialog:** a "Context limits" section lists the models of the provider that have a tuning entry, with Hard and Soft inputs, the recommendation ("Recommended: 200k hard / 152k soft · cost per request -9 %") and an Apply button that saves both limits of that model at once (`POST /api/v2/providers/{id}/context-limits`; `master.py context-tune --apply MODEL`). An applied limit wins over the provider-wide limit and works with `context_tuning.enabled` off. The provider-wide limits gain a soft limit (`master_soft`), and saving sends only the changed fields. A Claude native compaction window moves with the hard limit only when the settings file already holds one for the model.
- **Packaging check:** `tests/integration/check_package.py` builds the wheel, installs it into a fresh environment and starts its commands. It is skipped without a Python that has pip and setuptools 70.1 or newer.
- **Browser check:** `tests/integration/check_dashboard_browser.py` opens the page in headless Chrome and checks panels, script errors, overflow at desktop and phone width, and refresh. It is skipped without Chrome or Node.js.
- **`statusline.py`:** prints one status line and saves Claude Code's `rate_limits` to `<state dir>/claude-statusline.json`. `hooks.claude.example.json` and `hooks.claude.windows.example.json` set `statusLine` to it.

### Changed
- **Context tuning only recommends:** a recompute no longer changes the active limit of a model (`change_threshold` now only flags a recommendation that differs noticeably); a model without an active limit uses the configured limits. `context-limits.json` entries gain `recommended_soft`, `differs`, `applied` and the cost per request at the recommended limit; `held` and `changed` are removed.
- **README** is rewritten, with new pictures of the dashboard.
- **Parallel working copies no longer use Git:** `copy` copies the source folder tree (sha256 manifest of the base files) and `merge-copies` applies a standard-library three-way line merge (`difflib`) against the target; a rename counts as delete plus add. Options and registry are unchanged. `update.sh` / `update.bat` download the newest GitHub archive (`SESSION_MASTER_UPDATE_URL`; `--no-pull` updates from the checkout).
- **OS-specific calls** of the kit sit in one module, `platform_compat.py`, including program lookup, atomic replacement and cache folders.
- **Claude allowance source:** the plan windows (5h / weekly used %, remaining %, reset) come from `claude-statusline.json` (source `claude-statusline`). Windows past their reset are dropped; data older than `provider_quotas.claude_statusline_stale_hours` (default 6) is marked stale. When the file is missing or old (headless `claude -p` and IDE plugins draw no status line), `claude -p /usage` refills it (no model request; source `claude-usage`; at most once per `provider_quotas.claude_usage_ttl_seconds`, default 300). The transcript rate-limit scan stays the fallback.
- **Provider package:** provider-specific code moved out of `providers.py` into `session-master-kit/providers/`: `base.py` (`class Provider`, the whole interface with neutral defaults) and one `<id>.py` per provider. The registry (`PROVIDERS`, `iter_providers()`, `get_provider()`, `provider_ids()`, new `canonical_provider()` and `review_models()`) lives in `providers/__init__.py`; `import providers` is unchanged and old public names stay as wrappers. The installer, dashboard, hooks, quota checks, helper LLM backends, context tuning, session statistics and bundled plugins reach providers only through the registry; transcript formats, compaction settings and model server requests are provider methods, so a new provider is one file plus one `PROVIDERS` entry ("How to add a provider" in INSTRUCTIONS.md). `installer.py --prune` removes a leftover `providers.py`. Helper backend aliases also accept `openai` and `claude-code`. Contract test `tests/test-kit-provider-modules.py`.
- **Dashboard start:** token counts read from Claude transcripts are kept in `<state dir>/dashboard-usage-rows.json` (counts and message ids, no prompt text), so a restarted dashboard reads only the lines added since.
- **Dashboard refresh cost:** a snapshot reuses the 24 h / 7 d usage windows while their sources are unchanged (re-evaluated every minute) and the SQLite folder walk for 30 s; an unchanged refresh costs about a quarter of the CPU. A hidden browser tab does not refresh and refreshes at once when it becomes visible.
- The restart check of a running dashboard runs `dashboard.py --json` (was `--once`).
- `context_tuning.compact_buffer` defaults to 45000 (was 30000), so Claude Code compacts after the hard limit; with 30000 the compaction could start a few thousand tokens early. `context-tune --apply-claude` writes the new value.

### Removed
- **Original dashboard page:** `assets/dashboard.{html,css,js}`, `dashboard.py --html FILE` (the offline HTML export) and the original API routes (`/api/snapshot`, `/api/t-*`, `/api/q-*`, `/api/general-settings`, `/api/provider-quota`, `/api/improvement-comment`, `/api/kit-update`, `/api/kit-upgrade`, `/api/agent-output`, `/api/restart`, `/api/shutdown`); use `/api/v2`. `dashboard.py --json`, `--self-test` and `/api/server-id` stay; `--once` is an alias of `--json`. The page needs internet access for its libraries.
- The external usage CLI probe (binary lookup, subprocess call and its environment override), the `claude-usage-cache.json` cache and the `provider_quotas.claude_usage_cache_ttl_seconds` option.

### Fixed
- **`master.py copy`** refuses a source that needs more than half of the free disk space, and removes a partly written copy when copying fails.
- **Packaged install** (`pipx` / `uvx`) contains the `providers/` package and the dashboard files again.
- **Ollama on another host that is off or asleep:** a failed name lookup is kept for 15 s and is not repeated by the request itself; an expired answer is used once more while a background thread asks again, so a dashboard refresh does not wait for the host.
- **First load after a start:** the page frame appears at once with a loading note; before, the page stayed empty until every session transcript was read.
- **Helper LLM lock:** on a file system without hard links, taking over a stale lock no longer deletes a lock that became live in the meantime.
- **Tokens by agent:** an agent recorded again after a resume, or recorded under its task number, is counted once.
- `dashboard.py --help` prints the usage instead of starting a server.
- **Pre-compaction guard:** the soft limit counts as passed at the request that passed it, not at the next hook call, so a handover or memory file written in the same turn is fresh.
- `record_file_write` (the write log for `t-done --auto-size`) also records `apply_patch` calls with patch-only inputs (no `file_path`); the path is taken from the first `*** Add/Update/Delete File:` header.
- **Test suite:** a stand-in `claude` is first on `PATH`, so no test starts the installed CLI; the "calls in comments/strings are not indexed" check in `tests/default/test-kit-session-stats-search-and-context-cap.py` uses a unique call name.

## 10.10.0 - 2026-12-14

### Added
- **Pre-compaction guard (`precompact_guard.py`):** once the master's context passes the soft limit, the prompt hook adds a `CRITICAL: write handover, reference docs, memory BEFORE compaction` line, the Stop hook blocks the end of the turn once, and the PreCompact hook answers `{"decision":"block"}` until the handover file (and the optional `precompact_guard.memory_dir`) is newer than the first soft-limit crossing. `PRECOMPACT_GUARD_OFF=1` disables it; it fails open.
- **Compaction buffer:** `context-tune --apply-claude` writes `autoCompactWindow` = hard limit + `context_tuning.compact_buffer` (0 = none), so the provider's own compaction lands after the soft limit.
- **Idle-ready compaction:** `master.py compact-ready [--json] [--transcript FILE]` reports READY or DEFERRED with reasons (running sub-agents, live registered processes, unread inbox posts, stale handover, merge/rebase/cherry-pick/`index.lock` in progress, recent model request). With `main_context.auto_compact`, the hard-limit hook prints `compaction deferred: <reasons>` until the master is ready.
- **Task state DONE, PRE-RELEASE:** `t-prerelease N [NOTE]` keeps a finished task open until the release commit; `t-release [--project NAME] [NOTE]` closes all of them. The task loop and the dashboard hold such a task like a paused one.
- **Parallel working copies:** `master.py copy JOB` clones the committed HEAD into one folder per agent (`--source`, `--dest`; config `copies.source` / `copies.dir`); `copies` lists them. `merge-copies JOB...` applies each copy's changes with `git apply --3way` without committing, runs `--test CMD` after each copy, stops at the first conflict and resumes on rerun (`--dry-run`, `--force`, `--keep-both`, `--verbose`).
- **Question task links:** `q-add --task N[,N]` links questions to tasks (shown in `q-show`, `q-list`, `t-show`, `report --by questions` and the dashboard). `t-list`, `q-list`, `t-pause` and `t-resume` accept `--unassigned`; `t-project` and `q-project` label entries.
- **Provider self-test:** every provider with ledger activity in the last 7 days must show a model list and a remaining allowance; each gap opens one deduplicated improvement note (`dashboard.py --self-test`, Providers panel). Adds the known Gemini model list and a plan-budget allowance (`provider_quotas.budgets.<provider>`).
- **Helper LLM (`helper_llm.py`):** an optional free model on an Ollama-compatible server for small background jobs (off by default; one request at a time, a failing server is skipped for `down_ttl` seconds, no prompts logged). `doc-search.py q` and `code-search.py q` can rerank their best matches with it (`--helper` / `--no-helper`); `master.py helper status | ask | index`.
- **Search:** `code-search` indexes XML, `.properties`, JSON/JSON5 and YAML data entries (`code_search.data_entries`, `--code` / `--data`, `outline FILE`). `index-watch.py` re-indexes in the background; queries refresh a stale index after 15 s (`--no-index` skips). `smk setup --mcp` merges the `session-master-search` server into `.mcp.json`.
- **Task loop:** starts every runnable pending task up to the free slots (`task_loop.max_parallel`, default 6), nudges once for a finished agent whose task is still open, and reports tasks whose agents have all finished. Timings `stop_gap_seconds` 30, `inbox_gap_seconds` 120, `interval_seconds` 30, `stall_seconds`, `repeat_seconds`; `require_quota` setting; `task-loop status` shows heartbeat, stop/pause state and last error.
- **Dashboard:** tokens-per-hour table under the token chart; task groups by job-name words (`task_category_hints`); an "N hidden by the project filter" hint; sub-agent rows show tokens, requests, start and model.
- **Watchdog:** a quiet status file is not announced while the agent shows live signs (`tooling.watchdog_live_minutes`, default 60). A finished agent's report is forwarded once to the master's inbox as `agent-report`.
- **CLI:** `test-kit.sh --summary`; `brief JOB --register-only` / `--write FILE`; `q-answer N -- TEXT`; `master.py push-record` / `push-check` and an example pre-push hook count daily pushes (`push_limit_per_day`, default 3).

### Changed
- The configuration file is `session-master-config.json` (older names are still read).
- Hard-rule and brief templates say "Make minimal code changes".
- `dashboard --stop` only stops a process that answers like a dashboard.
- Benchmark output goes to `$SESSION_MASTER_BENCH_DIR`, else `$XDG_CACHE_HOME/session-master-kit/bench`, else `~/.cache/session-master-kit/bench`.
- `install` removes leftover temp files of an interrupted install and lists files that left the kit (`--prune` moves them to `.state/`).
- `doc-search` and `code-search` exit 1 when nothing is found; `todo-open.py` without a TODO file prints `no TODO.md (0 open items)` and exits 0.

### Fixed
- An inbox post is no longer lost when the previous post was cut mid-line; a lease whose heartbeat lies in the future is judged by its owner.
- Hooks fail open on non-object payloads and wrongly typed fields; `fd` redirects (`2>&1`) no longer count as writes to protected files.
- Missing option values print the usage and exit 2; `Q12` / `T12` are accepted everywhere; corrupt ledgers are kept as `ledger.json.corrupt-*`.
- **Dashboard:** task-group USD includes agent token events and an "unattributed" row makes groups add up to the window totals; runs in both the token ledger and the statistics are counted once; failed SQLite inspection, malformed ledger rows and unknown routes (now 404) no longer break the page.

## 10.9.0 - 2026-12-14

### Added
- **Task state PAUSED:** `t-pause N [REASON]` / `t-resume N`, bulk `--project NAME` forms, and `t-list --paused`. A paused task stays open, is listed after active ones and is skipped by the task loop and `t-progress --next`; `t-status` resumes it and `t-done` is allowed. Dashboard: PAUSED badge, dimmed card, Pause / Resume buttons and a "Hide paused" toggle.
- **Question projects:** `q-add --project NAME` stores a project label like `t-add` (default `MASTER_TASK_PROJECT`, else the project folder name); `q-list --project NAME` and `t-list --project NAME` filter by it. The dashboard project selector covers open tasks, completed tasks and open questions.
- **Per-model context limits (opt-in):** with `context_tuning.enabled`, the main-context hook uses a hard/soft limit per model, computed from `session-stats.jsonl` as the restart point with the lowest cost per useful request. Floor per tier (`min_hard_limit`: top and deep 200k, mid 150k, light 100k); ceiling `max_hard_limit` (default `main_context.hard`). Medians cover 7 days; the active limit moves only when the recommendation differs by more than 10 %; recomputed at most daily.
- **`master.py context-tune [--json] [--dry-run] [--ledger F] [--apply-claude [--settings F]]`** prints per model the inputs and the result plus the native compaction setting per provider; `--history [N] [--model M]` prints the recompute history.
- **Compaction at the hard limit:** `main_context.auto_compact` (opt-in) makes the hard-limit message ask for the handover first and then for exactly one user action (`/compact`, `/compress` on Gemini CLI). Claude Code `autoCompactWindow` per model is written with `--apply-claude`.
- **Compaction safety:** a PreCompact/PreCompress snapshot of the master role, lock fence, running agents and handover; SessionStart `compact` re-checks the live lock and re-injects role, agents and handover pointer. `compactions.jsonl` logs each compaction; new plugin event `post_compact`.
- **Root-folder scripts:** `add-task`, `dashboard` and `update`, each as `.sh` and `.bat` (`kit_cli.py`).
- **Dashboard sub-agent console:** a row opens a modal with the newest 200 lines (at most 64 KB) of the agent's transcript, refreshed every 3 s via `GET /api/agent-output?name=NAME`.

### Changed
- **JSON5 configuration:** the example configuration is `session-master-config.json` (a comment on every setting). The kit reads `session-master-config.json`, then `session-master.json`, then `session-master.example.json` in `.claude/` and in the kit folder (the later folder wins per key). `providers.json5_loads` accepts comments, trailing commas, unquoted and single-quoted keys and strings, and hex and signed numbers.
- **Ollama host:** the kit queries `SESSION_MASTER_OLLAMA_HOST`, then `ollama_host` in the configuration, then `OLLAMA_HOST`. Host names resolve IPv4-first and are cached for 10 minutes, so mDNS names (`host.local`) no longer wait about 5 s for an IPv6 answer; `/api/tags` results are cached per process (60 s; failures 15 s).
- Hook and settings examples moved from `hooks-examples/` to `examples/hooks/`.

## 10.8.1 - 2026-12-14

### Added
- **Modal dashboard dialogs:** the page behind a dialog is inert, focus stays inside, and a backdrop click no longer closes it. Auto-refresh waits while a dialog, popover or menu is visible.
- **Kit checkout guard:** ledger writes refuse to write the ledger of a kit checkout unless `MASTER_LEDGER_FILE` or `SESSION_MASTER_KIT_LEDGER_OK=1` is set.

### Fixed
- **Windows file sharing:** atomic writes and unlinks of shared state retry `PermissionError` for up to 2 s; readers retry too.
- **Corrupt state:** an unreadable `master.json` is moved aside by `claim` (`master.json.corrupt-<time>`); an unparseable `procs.json` / `file-locks.json` is backed up, not overwritten; a broken inbox line shows as a placeholder post.
- **Token records:** `agent-done` adds no second record when `t-tokens --agent` already recorded the agent; `t-tokens N --note REASON -- -TOKENS` records a correction. Codex cached and reasoning tokens and Gemini cached prompt tokens are no longer counted twice.
- **Dashboard:** concurrent requests share one snapshot computation; one-shot `dashboard --json/--once/--html` time out after `MASTER_DASHBOARD_TIMEOUT` (default 120 s); restart on Windows starts a new process; the hourly chart no longer counts a transcript twice.

## 10.8.0 - 2026-12-14

### Added
- **Task loop:** Stop/UserPromptSubmit hooks and an optional background loop push the master to start pending tasks and check tasks stalled for over 5 minutes. `task-loop start|stop|status`; autostart on claim and handover-start; `SESSION_MASTER_NO_TASK_LOOP=1` disables it. Skipped for a non-master, a paused session or low provider quota.
- **Lease locks:** heartbeat leases with TTL, jittered backoff and guarded stale reclamation; the file-claim registry uses a lease (fixes a lost-write race).
- **Model tiers:** the Agent hook refuses top/deep sub-agent models without a brief reason and warns when no model is set (mid by default).
- **CLI:** `t-show N` / `q-show N`; `inbox` hides the master's own posts (`inbox --full`); `brief --repo PATH`, `brief --task`; `close-status --auto`; `t-add -- TEXT`; `installer.py --drift TARGET`; status-file watchdog.

### Changed
- `master.py` is split into `master_lock.py`, `master_state.py`, `master_hooks.py`, `master_tooling.py` and `master_plugins.py`; behaviour is unchanged.
- Hook and settings examples moved from the repository root to `hooks-examples/`.
- A task left in progress by a finished agent returns to idle with a note.

### Fixed
- `_opt` no longer crashes when a flag is last; an explicit `SESSION_MASTER_PROVIDER` wins over ancestor detection.

## 10.7.1 - 2026-12-14

### Added
- **`smk setup .`:** the packaged CLI prepares a project; the package includes the dashboard assets.
- **Task progress plugin:** `task-loop-check` reports pending and stalled tasks; pause or resume checks for the current master session without changing provider preferences.

### Changed
- Model tiers and context limits are set per provider. Routine agent briefs default to the mid tier; top and deep tiers need a task and a justification. Activity labels stay available for reporting.
- The dashboard title link and version check use the same repository URL.
- Pending tasks can be edited from their details panel without losing existing settings; dashboard forms warn before discarding unsaved edits.

## 10.7.0 - 2026-12-13

Support for 11 coding-agent providers.

### Added
- **Providers:** the installer creates handover instructions for Claude Code, Gemini/Antigravity, GPT/Codex, Cursor, Windsurf, Cline, OpenCode, Aider, GitHub Copilot CLI, Kiro and Ollama; `install --dry-run` previews the changes and project-authored files are preserved. Provider hook examples ship with the installed kit.
- **Model pickers** show verified Codex models and installed Ollama models and distinguish an empty catalog from a failed probe.
- **`master.py quota`** checks provider availability before delegation (Codex account limits, transcript signals, local budgets, manual overrides).
- **Dashboard:** create, start, prioritize and close tasks, answer questions, and configure provider routing and quota thresholds; panel settings and token chart ranges persist across refreshes. The SQLite panel shows search yield, empty reads, mean and p95 command latency, file reuse and reindex counts for Code and Docs.
- **Coordination:** master claims and elections advance a persistent fencing token and use process start times to detect PID reuse; when ownership cannot be verified, the kit preserves the lock and blocks protected writes. Ledger writes are atomic. `archive-state` archives handled inbox posts and closed items.
- **Plugins:** `master_notes` lets agents request questions for master review (`improvements queue` turns actionable notes into tasks); the host telemetry plugin records bounded events with hashed identifiers.

### Fixed
- Startup on Python 3.8-3.11, Windows locking and transcript discovery.

## 10.5.1 - 2026-12-11

### Fixed
- **CI:** the optional macOS run is its own `macos` job (`timeout-minutes: 20`, `continue-on-error`) that `release` does not need; a macOS runner that never started no longer cancels the `unix` job and skips `release`.
- `tests/default/test-kit-ledger-fields-and-task-reports.py` accepts `wait 0s` or `wait 1s` in the task `- Ledger:` line.

## 10.5.0 - 2026-12-10

### Added
- **Duplicate-read guard (`reread-guard-hook.py`):** an opt-in PostToolUse hook that nudges the agent to use `code-search.py` / `doc-search.py` when an unchanged file is read `reread_guard.threshold` times (default 3).
- **Per-provider context thresholds:** `by_provider.{claude,gemini,gpt}` overrides in `main_context` and `context_cap`.
- **Cross-provider mailbox:** `post --to TARGET` and `inbox --for TARGET` give durable addressed messages in `master-inbox.jsonl`.
- **File claim leases:** `lock-files JOB PATH...`, `unlock-files JOB` and `file-locks` keep advisory claims in `<state_dir>/file-locks.json`; `master.py hook` blocks edits by other live sessions to claimed files.
- **Efficiency and USD reporting:** `master.py report` shows cache hit, re-reads and estimated spend (`pricing` in the configuration) and a `providers` table (`--by provider`, `--metric usd`).
- **Live dashboard (`dashboard.py` / `master.py dashboard [--port 8765] [--once] [--html FILE] [--json]`):** a stdlib HTTP server with the context meter, spend, provider comparison, top activities, open tasks and questions, active agents and file locks.

## 10.4.0 - 2026-12-10

Native support for Gemini (Antigravity and Gemini CLI) and GPT (OpenAI Codex) next to Claude Code.

### Added
- **Provider layer (`providers.py`):** session and process detection for `claude`, `agy` / `gemini` / `antigravity` and `codex`, plus neutral environment aliases (`SESSION_MASTER_PROJECT_DIR`, `SESSION_MASTER_DIR`, `SESSION_MASTER_PID`, `SESSION_MASTER_PROVIDER`).
- **Multi-protocol hooks:** the hooks detect Antigravity, Gemini CLI, Codex and Claude Code payloads and normalise tool names (`run_command` / `run_shell_command` / `shell` to `Bash`, `edit_file` / `replace` / `apply_patch` to `Edit`, `invoke_subagent` / `spawn_agent` to `Agent`).
- **Multi-provider transcripts:** `session-stats.py [--provider claude|gemini|gpt|all]` and the hooks read the transcripts of all three providers.
- **Model tiers per provider:** `top`, `mid`, `light` and `deep` map through `model_tiers`; explicit model names pass through.

## 10.3.1 - 2026-12-10

### Fixed
- **Release job race:** two quick pushes ran two release jobs in parallel and the second `gh release create` failed. The release job runs in concurrency group `release-main` (one at a time, none cancelled), and the skip check also asks the remote (`git ls-remote --tags origin`) for the tag.

## 10.3.0 - 2026-12-10

### Added
- **`fable` model tier:** an exception tier for agents that need extended thinking beyond the top model; never a default. `brief JOB --model fable` is refused without `--fable-reason "TEXT"` (at least 20 characters); the brief's MODEL line then reads `fable (reason: TEXT)`. The default model stays `top` (opus).
- **Report periods:** `master.py report --daily | --weekly | --monthly` equals `--days 1 | 7 | 30` with a trend against the previous period of the same length; combining them with each other or with `--days` is refused.

## 10.2.0 - 2026-12-10

Per-task token, time and model accounting, and the `report` command.

### Added
- **Ledger fields:** every new ledger event gets `ts` with the UTC offset and `kit` (the kit `VERSION`); new items get `batch` (`--batch ID` sets it).
- **Tokens, time and model per task:** `t-tokens N[,N] TOKENS [--seconds S] [--model ID] [--agent A] [--kind K] [--note TEXT]` (`1200`, `340k`, `1.2M`; seconds or `45s`, `1.5h`, `2h10m`, `1d4h`). `brief JOB --task N[,N]` and `agent-add ... --task N[,N]` link an agent to tasks; `agent-done AGENT [--tokens N] [--model ID] [--kind K] [--task N[,N]] [--seconds S | --duration-ms MS]` writes a `tokens` event for every linked task and splits one count evenly over several tasks.
- **Task fields:** `t-add --category C` / `t-set N --category C` (config `task_categories`); `t-done N RESULT --outcome done|failed|superseded|cancelled|duplicate`; `t-reopen N --reason markup|taste|bug|misread|other`; `t-redo`, `t-spend N --usd X`, `t-wait N start|end`, `t-link`, `t-size`, `t-check`.
- **Question fields:** `q-add --task N --agent JOB --session NAME --model ID --source chat|demo|review|agent-report --category taste|story|technical|rules|spend|release --blocks N[,N]`; `q-asked N --reason TEXT`; `q-answer --type`; `q-cost N [--tokens T] [--usd X]`; `q-rule`.
- **`report [--days D] [--by task|category|kind|model|kit|activity|tool|file|questions] [--metric tokens|time|usd] [--top N] [--md]`:** ranked tables with share of the total and, with `--days D`, the trend against the D days before.
- **Plugin API 10.2.0:** events `t_tokens` and `ledger_event`.
- All new writes are master-only (`BLOCKED (master lock)` in other sessions).

## 10.1.0 - 2026-12-10

### Added
- **Plugin hooks:** `master.py prompt-hook` (UserPromptSubmit), `session-hook` (SessionStart), `post-hook` (PostToolUse, observe only) and `event-hook` (SubagentStop, PreCompact, Notification, SessionEnd) call the plugin callbacks `on_prompt`, `on_session_start` and `on_post_tool` and fire the events `subagent_stop`, `pre_compact`, `notification` and `session_end`. All fail open.
- **Plugin API 10.1.0:** `api.emit` (events `plugin.<plugin>.<event>`), the actions `api.post`, `api.ask`, `api.task`, `api.spawn`, `api.after_demo`, `api.lock`, `api.notify` (`MASTER_NO_NOTIFY=1` disables) and `api.run` (list arguments only, process group killed on timeout, output capped at 4096 characters), and storage `api.sqlite(name)`.

## 10.0.0 - 2026-12-10

### Changed
- **One kit folder per project:** the kit installs into `<project>/session-master-kit/` with its scripts, `VERSION`, `templates/`, and the project's own `plugins/`, `briefs/` and `session-master.json`. `master.py install PROJECT [--dry-run]` copies changed kit files atomically and never touches `plugins/`, `briefs/` or the configuration.
- **Project from the script location:** scripts in `<project>/session-master-kit/` use `<project>` regardless of the working folder. `session-master-kit/session-master.json` is read after `.claude/session-master.json` (kit-folder keys win).

### Added
- **Configuration keys:** `state_dir` (`CLAUDE_MASTER_DIR` wins), `messages` (rewording of hook, inbox, Stop-hook, election and brief texts with `{fields}`), `questions_head`, `tasks_head`, `tooling.brief_write` and `tooling.handover_template`.

## 9.10.2 - 2026-12-10

### Added
- `PLUGINS.md`: the plugin development and adoption guide (trust model, quick start, folder layout, API reference, events table, `hook_check` decision format, error isolation, load order, `requires`, the example plugins, a test template, troubleshooting).

## 9.10.1 - 2026-12-10

### Fixed
- **`ledger-import`** keeps multi-line entries word for word (stored in the `add` event as `raw` and `raw_closed`), so regenerated views are byte-identical to the source markdown.
- `ledger-stats` no longer counts imported closes as "closed today".
- Session detection ignores MCP node servers: `is_claude_cmd` matches `node` / `bun` only when a path part is named `claude-code` (as in `.../@anthropic-ai/claude-code/cli.js`).

## 9.10.0 - 2026-12-10

### Added
- **Plugins:** every `plugins/*.py` with a `register(api)` function (config `plugins.dirs`, `plugins.files`) is loaded in name order; files starting with `_` are skipped; `plugins.enabled` / `plugins.disabled` select plugins and `MASTER_NO_PLUGINS=1` loads none. A failing plugin is reported in one stderr line and skipped; the kit never downloads plugins.
- **Plugin API 9.10.0:** `command`, `on_claim`, `on_status`, `on(event, func)` for `agent_add`, `agent_done`, `proc_add`, `proc_end`, `q_add`, `q_answer`, `t_add`, `t_done` and `handover_check`, `brief_pitfalls`, `hook_check` (PreToolUse allow/deny; deny wins), `config(section)`, `state_path(name)` and `log(...)`.
- **`master.py plugins [--check]`** lists loaded, failed, skipped and disabled plugins; `--check` exits 1 on any problem.
- **Example plugins** in `examples/plugins/`: `deploy_gate`, `keep_awake` and `activity_log`.

## 9.9.0 - 2026-12-10

### Added
- **Ledger for questions and tasks:** an append-only JSONL file (`docs/ledger.jsonl`; config `tooling.ledger_file`, env `MASTER_LEDGER_FILE`) with the events `add`, `asked`, `note`, `status`, `answer`, `superseded`, `done`, `reopen`. It is the source of truth; `open-questions.md` and `open-tasks.md` are views regenerated after every `q-*` / `t-*` write.
- **Question options:** `q-add` warns when option (b) or later is labelled but (a) is not; `q-add --supersedes N` moves Q N to Answered as `superseded by Q<new>`.
- **STOP POINT:** an optional brief field naming an assumption to measure first; if the measurement contradicts it, the agent stops and reports options with costs.
- **`context_cap_hook`:** config key (`"off"` or `"on"`, default `"on"`) that disables `context-cap-hook.py` and silences the `claim` warning.

### Changed
- `proc-wait` runs best with Bash `run_in_background` and `timeout` 7200000; it prints `re-arm: start proc-wait again` when stopped by SIGTERM.

## 9.8.0 - 2026-12-09

### Added
- **`feedback-ledger.py`:** a ledger for feedback items (one JSON file each) with the statuses OPEN, FAIL, PASS, QUESTION, WAIVED, LEGACY and EMPTY and the commands `scan`, `verify`, `assign`, `waive`, `ack`, `waive-before`, `baseline`, `open`, `report`, `installed` and `stop-hook`. Config key `feedback_ledger`. The Stop hook blocks once per new unassigned item and fails open.
- **Haiku tier** in the model tiering text: read-only mechanical sweeps with a clear pass/fail, never judgement, design, code edits or user questions.

### Changed
- `"context_cap": false` (or `"enabled": false`) silences the `CONTEXT CAP hook NOT installed` line of `claim`.
- `master.py` subcommands with missing or wrong arguments print one usage line and exit 2.

## 9.7.2 - 2026-12-09

### Added
- **Release job** in `.github/workflows/tests.yml`: on a push to `main`, after the `unix` and `windows` jobs pass, it creates tag `v<VERSION>` and a GitHub release with `session-master-kit-<VERSION>.zip` and this file's section for that version as the notes, unless the tag exists.

## 9.7.1 - 2026-12-09

### Changed
- CI: the `macos-latest` entry is optional (`continue-on-error`) and emits a `::warning` instead of failing the run.

## 9.7.0 - 2026-12-08

### Added
- **Handover size check:** `claim` and `handover-age` print `HANDOVER TOO BIG` above 60 lines or 5000 characters (config `handover.max_lines`, `handover.max_chars`).
- **`master.py start-load`** prints the characters and estimated tokens of every file loaded at session start, biggest first.
- **`todo-open.py`** prints the TODO file (`--file`, config `todo_file`, default `TODO.md`) without AUDIT blocks.
- **`close-status --all "REASON" [--min-hours H] [--dry]`** closes every listed status file not updated for H hours (default 24).

## 9.6.0 - 2026-12-08

### Added
- **Question defaults:** `q-add --default "keep as is"` (or `--default b`) stores `- Default (OK =): ...`; `q-note N[,N]` prints a one-line text for demo notes.
- **Build check:** `build-stale.py` adds `WAIT for agent X` when a running agent's status file or brief names a newer source file; `master.py code-agents [FILE...]` lists such agents.
- **`close-status JOB "reason"`** appends a dated line and `STATUS: DONE`.
- **Main-context hook (`main-context-hook.py`, UserPromptSubmit):** over the soft limit (200k) it suggests a new session at the next break; over the hard limit (300k) it tells the session to hand over. Config `main_context`.

## 9.5.0 - 2026-12-08

### Added
- **One shared index per project:** `code-search.py` and `doc-search.py` store their SQLite files in `$CLAUDE_RAG_DIR`, else `<state dir>/rag`, outside the repository.
- **Worktrees share the index:** a git worktree resolves to its main checkout.
- **Root guard:** an index remembers its source folder; `index` for another folder exits 2 with a hint (`CLAUDE_RAG_DIR` for a separate index, `--force-root` to replace it).

## 9.4.0 - 2026-12-08

### Added
- **Exact session identity:** `claim` stores the Claude Code session id and messaging socket in the lock.
- **`brief` writes the brief file** to `tooling.briefs_dir`/JOB.md; `brief-check JOB` exits 1 while `<placeholders>` are left; `brief --continues JOB2[,JOB3]` lists the continued job's status file first.
- **GitHub Actions** (`.github/workflows/tests.yml`): `tests/test-kit.sh` on Ubuntu (Python 3.12 and 3.8) and macOS, `tests/test-kit-windows.py --real` on Windows.

### Changed
- `code-search.py` and `doc-search.py` open SQLite in WAL mode with a 30 s busy timeout, so several processes can share one index.

## 9.3.0 - 2026-12-07

### Added
- **`brief JOB` registers the agent** (`--no-register` only prints).
- **Load warnings:** `brief` and `agent-add` warn when the 1-minute load exceeds `tooling.max_load` (default 12) or `tooling.max_heavy_agents` (default 4) agents run.

### Changed
- `after-demo`, `post`, `q-add`, `t-add` and `brief` refuse text that starts with `-`.
- The after-demo watcher starts detached with its own log (`after-demo.log`).

## 9.2.0 - 2026-12-07

### Added
- **`code-search.py`** (SQLite FTS5, standard library only): `index`, `q "words"`, `def NAME`, `outline CLASS [REGEX]`, `callers NAME`, `callees SYMBOL`, `uses TYPE`, `hier CLASS`, `stats`. Per symbol it returns file:line, signature and first doc sentence, plus a call, `new T`, member-use and class-hierarchy graph. Java has a brace parser; other languages use patterns.
- **Configuration:** the key `code_search` (or `index --config FILE`) sets `roots`, `extensions`, `exclude_dirs`, `exclude_regex`, `include_regex`, `skip_fts_owners` and `data_files`.

## 9.1.1 - 2026-12-07

### Added
- README "Measured token savings": a before/after table refreshed from the stats ledger with every release.

## 9.1.0 - 2026-12-07

### Added
- **Token statistics:** `session-stats.py` reads the Claude Code transcripts of the project (main session and sub-agents) into a ledger in the state dir: requests, input, cache-read, cache-creation and output tokens, base and peak context, tools with result size and cost weight, biggest results and files read more than once.
- **`doc-search.py`** (SQLite FTS5, BM25): `q "question"` returns the top 3 matching doc sections instead of whole files; `section FILE "Heading"`, `toc FILE`, `index`, `stats`. Config key `doc_search`.
- **Context-cap hook (opt-in):** `context-cap-hook.py` tells a sub-agent whose context passes the cap (default 150k tokens) to write its status file and finish, again at 1.5 x the cap. `STATUS: PARTIAL <what is left>` counts as a final status line.
- **Versioning:** the `VERSION` file and `master.py version`. Tests moved into the kit: `tests/`.

## 9.0.0

### Added
- **OS independence:** `master.py` and the hooks run on macOS, Linux and Windows with Python 3.8+ and the standard library only; OS differences sit in the "PLATFORM HELPERS" section of `master.py` (file locks, process table, session detection). `session-procs.py` replaces the zsh script. `master.py platform-check` self-tests the helpers.
- **Keep-awake** on every OS: `caffeinate` (macOS), `systemd-inhibit` (Linux), `SetThreadExecutionState` (Windows).

## 8.0.0

### Added
- **Tasks file:** `t-add`, `t-list`, `t-status` and `t-done` keep open work in `docs/open-tasks.md`. The questions and tasks files are master-only by default.

## 7.0.0

### Added
- **`STATUS: DONE`** (or `STATUS: FAILED <why>`) ends an agent's status file; `procs`, `proc-wait` and `status-all` use it.
- **Auto-register hook:** a PostToolUse hook on the Agent tool registers every agent whose brief names a status file.
- `status-all`, `archive`, `handover-age` (`HANDOVER STALE` warning); numbered questions (`q-add` needs `--title`) with a Stop-hook reminder.

## 6.0.0

### Added
- **Keep-awake:** `master.py caffeine [MINUTES|stop|status]` keeps the machine awake; each master action renews it to one hour (`MASTER_NO_CAFFEINE=1` turns that off).

## 5.0.0

### Added
- **After-demo queue:** `after-demo "cmd"` runs queued commands once the open demo or app has closed.
- **Questions file:** `q-add`, `q-list`, `q-asked` and `q-answer` keep unanswered questions in `docs/open-questions.md`.
- **`brief JOB`** fills the brief template; `build-stale.py` reports whether sources are newer than the last build.

## 4.0.0

### Added
- **Debounced batching:** related user messages wait 20 seconds so they reach an agent as one message; stop and cancel messages go out at once.

## 3.0.0

### Added
- **Token savings:** model tiering, one owner agent per job, short HOW TO sections and a fixed six-line report.
- **Token ledger:** `agent-done --tokens` records each finished agent; `tokens` shows totals by kind and model.

## 2.0.0

### Added
- **Hard-rules file** that every agent must read, enforced by `agent-brief-hook.py`; a brief template with acceptance checks and a judgement-calls section.
- **Install gate (optional):** `write-gate-hook.py` allows writes into important output folders only through the project's install script.

## 1.0.0

### Added
- **Master session:** the newest session claims a master lock; if no master is alive, the youngest live session is elected.
- **Durable inbox** for reports and questions, a **process and agent registry** with orphan and quiet detection, and a **hook** that keeps protected files and master-only commands to the master.
- `session-procs.sh` lists what a session still has running.
