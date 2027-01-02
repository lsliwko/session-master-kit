"""The help blocks of `master.py --help` / `help NAME` and the plugin API cheat sheet."""
from smk.pluginhost import loader
from smk.session import home


HELP = {
	"text-1": """Provider-neutral master session lock for supported AI coding assistants in one project (see INSTRUCTIONS.md of the session-master kit).

Session identity uses available provider host/session metadata; never substitute a short-lived CLI or helper PID.
Install (10.0.0): this folder is <project>/session-master-kit/ (master.py, tools, templates/, plugins/, session-master-config.json);""",
	"install-intro": """`master.py install PROJECT` copies it there, `master.py migrate` moves an older tools/session-master/ (or a fork) into it.""",
	"text-2": """Project: the folder above <project>/session-master-kit/; other locations: $SESSION_MASTER_PROJECT_DIR and provider-specific compatibility aliases, else the nearest folder with .git/.claude.
State dir: $SESSION_MASTER_DIR (provider-specific compatibility aliases are also accepted), else config "state_dir", else ~/.cache/claude-master/<project folder name>/, or <name>-<hash>/ when another project of that name owns the first one ( lock, inbox, procs registry).
Project config (optional): session-master-kit/session-master-config.json (older location .claude/session-master-config.json is read too; the
kit-folder file wins per key), see INSTRUCTIONS.md.
""",
	"emergency": """  python3 -I session-master-kit/master.py emergency stop|check|resume   # suspend, inspect or restore this installation""",
	"services": """  python3 -I session-master-kit/master.py services stop|start NAME   # change one persistent service stop""",
	"claim": """  python3 -I session-master-kit/master.py claim NAME   # become master and show unhandled answers""",
	"status": """  python3 -I session-master-kit/master.py status       # who is master, alive?, older sessions""",
	"who": """  python3 -I session-master-kit/master.py who [--me NAME]  # live master name; no live master -> youngest repo session elected (--me: claim if it is me)""",
	"projects": """  python3 -I session-master-kit/master.py projects     # local registry and project names, including home
  python3 -I session-master-kit/master.py projects check   # read only: entries whose name and stored folder ID disagree
  python3 -I session-master-kit/master.py projects add NAME [--alias A]... [--folder DIR]   # store a name, more aliases or a folder""",
	"am-i": """  python3 -I session-master-kit/master.py am-i         # exit 0 = this session is master (or no live master)""",
	"hook": """  python3 -I session-master-kit/master.py hook         # PreToolUse hook (.claude/settings.json): blocks master-only actions""",
	"git-gate": """  python3 -I session-master-kit/master.py git-gate open [--for commit|push|both] [--minutes N]
                                               # claimed master only, one plain home Git command (default commit, 5 minutes). Both permits either once. Not with "git": "commit": there git-commit is the way.""",
	"perf": """  python3 -I session-master-kit/master.py perf [--days N] [--json]   # speed log of the dashboard: per panel median, 95th percentile, longest and time-outs, the page's first load and refresh, server load, each day and kit version of the last 14 days (--days N: period of the first part, default 1); off: "dashboard": {"perf_log": false}; warning post when a refresh stays over "dashboard": {"perf_warn_seconds": 5} (0 = no warnings)""",
	"git-commit": """  python3 -I session-master-kit/master.py git-commit --task N [--project KEY] [--repo NAME] [--message TEXT] [--dry-run] [--with-earlier] -- PATH...
                                               # claimed master only, repository with "git": "commit". --repo selects an extra repository by folder name. --dry-run shows what would happen.""",
	"write-allow": """  python3 -I session-master-kit/master.py write-allow [PATH "REASON" [--hours 24] | PATH --remove] [--project KEY]
                                               # claimed master only: agents may write PATH, outside docs, tools and the code folders, because the user asked for it; no arguments = list""",
	"post": """  python3 -I session-master-kit/master.py post --from NAME "TEXT"   # durable copy of a report/question for the master; prints master name""",
	"inbox": """  python3 -I session-master-kit/master.py inbox        # master: unread posts (numbered); survives master crashes/changes""",
	"listen": """  python3 -I session-master-kit/master.py listen [--quiet SECONDS]   # the listener of the master, one at a time (exit 5: one runs already): inbox-wait that also watches the agents. At once for the author, STOP, alarms, failed agents and "QUESTION:" / "BLOCKED:" posts of running agents; agent ends and new status lines with an agreed word (listener.ready_words: READY TO INSTALL, PART n READY, ...) after listener.collect_seconds (180) from the first one, together with the unread posts, later while the master is busy (listener.busy_max_seconds); a running agent without a sign of life for listener.silent_minutes (20, 0 = off) and other posts with the next wake, after --quiet s (default 7200) at the latest; out-of-date task-loop posts are dropped. Start it again after every end. Agents started with agent-run --detach are reported by it alone""",
	"agent-tell": """  python3 -I session-master-kit/master.py agent-tell JOB "TEXT" | JOB --file F | JOB --list   # master only: a message (at most 8000 characters) to an agent-run job that runs; --list shows when each was delivered""",
	"agent-mail": """  python3 -I session-master-kit/master.py agent-mail   # inside an agent run: print the new messages of the master, each once (providers without a delivery hook)""",
	"inbox-wait": """  python3 -I session-master-kit/master.py inbox-wait [--pid N] [--hours 2] [--other-after S] [--every 5]   # run as a background call of the master: ends (and prints all unread posts) when posts wait while the session is idle; dashboard posts, STOP, service failures and allowance or disk alarms at once, others --other-after s after the first one (default: the common window task_loop.wake_batch_seconds, 300, shared with ended agents; off: 600); exit 0 posts, 3 nothing within --hours, 4 session ended; start it again after each wake""",
	"ack": """  python3 -I session-master-kit/master.py ack N        # master: mark inbox posts up to N as read, never one above N""",
	"doc-exclude": """  python3 -I session-master-kit/master.py doc-exclude [--undo] docs/a.md docs/b.md
                                                 # Master only. Skip this pair in future consolidation suggestions. Use --undo to restore it.""",
	"proc-add": """  python3 -I session-master-kit/master.py proc-add --from NAME PID "WHAT IT DOES" [--log FILE] [--status FILE]
                                                 # register a long-running process (registry procs.json in the state dir)""",
	"agent-add": """  python3 -I session-master-kit/master.py agent-add --from NAME AGENT "WHAT IT DOES" --status FILE [--task N[,N]] [--device NAME]... [--run-id ID [--worker-pid PID --worker-start START] [--provider P] [--model M] [--effort LEVEL]] [--est DURATION] [--context-limit N|research|max|max-window] [--work-dir DIR | --no-work-dir]   # register a sub-agent (--est: estimate for the linked tasks that have none; --context-limit: required with a top or deep --model)""",
	"agent-device": """  python3 -I session-master-kit/master.py agent-device JOB NAME|--clear   # add a device or clear all manual tags for this run""",
	"agent-message": """  python3 -I session-master-kit/master.py agent-message send JOB "TEXT" | list [JOB] | forward N | forwarded N | failed N "REASON"
                                                 # (10.2.0: --task links it to tasks T<n>; its tokens go to them at agent-done)""",
	"index-use": """  python3 -I session-master-kit/master.py index-use [JOB] [--json]   # search and whole-file read counts from agent transcripts""",
	"agent-run": """  python3 -I session-master-kit/master.py agent-run JOB BRIEF_FILE [--provider P] [--model M] [--effort LEVEL] [--root DIR] [--task N] [--kind K] [--length short|long] [--context-limit N|research|max|max-window] [--context-reason TEXT] [--model-reason TEXT] [--limit MINUTES | --no-runtime-limit] [--startup-timeout SECONDS] [--run-id ID]
                                                 [--work-dir DIR] [--status FILE] [--ground-rules FILE] [--workspace] [--runs-log FILE] [--provider-arg=ARG ...]
                                                 [--with-tools TOOL[,TOOL]] [--with-mcp NAME[,NAME]] [--full]
                                                 [--then JOB BRIEF_FILE KIND]... [--group NAME]   # chain: start the next job when the one before ended with STATUS: DONE (at most 4 jobs); group: one wake-up when its last job ends
                  python3 -I session-master-kit/master.py agent-run --follow-up JOB TEXT_FILE [--limit MINUTES | --no-runtime-limit] [--context-limit N|research|max|max-window]""",
	"agent-done": """  python3 -I session-master-kit/master.py agent-done AGENT [--force] [--run-id ID] [--tokens N --model M --kind K] [--task N[,N]] [--seconds S | --duration-ms MS] [--result good|fixed|partial|bad] [--rework N] [--note TEXT]
                                                 [--files F --plus P --minus M --assets A]   # finished (+ token ledger line;
                                                 # 10.2.0: + "tokens" events (tokens, time, model id) of the linked tasks, split evenly)""",
	"finish": """  python3 -I session-master-kit/master.py finish JOB --patch FILE [--result TEXT]   # master, after the install:
	                                                 # the project's finish_steps, agent-done and, with --result, t-done""",
	"models": """  python3 -I session-master-kit/master.py models [--kind K] [--json]   # agent results by provider, model and kind, with medians and recent notes""",
	"tokens": """  python3 -I session-master-kit/master.py tokens [--days D]   # token ledger: per kind/model totals, biggest agents (10.2.0: + per task)""",
	"procs": """  python3 -I session-master-kit/master.py procs [--all] # registered processes + agents: owner, state, what, log tail""",
	"proc-wait": """  python3 -I session-master-kit/master.py proc-wait [PID ...]  # blocks until one (default: any registered live) process ends; run with
                                                 # Bash run_in_background AND timeout 7200000 (max; the default background limit is 30 min)
                                                 # -> the harness wakes the session when it ends; after a stop by a signal: start it again (9.9.0)
  python3 -I session-master-kit/master.py proc-wait [PID ...] [--file F --match REGEX] [--timeout SECONDS]
                                                 # one wait inside a command: ends when a PID ends or a line of F matches
                                                 # (exit 0), else after SECONDS (default 540; exit 3); prints one line""",
	"text-3": """""",
	"after-demo": """python3 -I session-master-kit/master.py after-demo [--pid N] [--from NAME] "COMMAND"   # queue: runs when the open demo/process (tooling.busy rules) is gone, or PID N ends
                                               # (several projects: the demos of the project of the working folder; from the home: of every project)
                                               # (9.3.0: the watcher runs DETACHED, own log; a COMMAND starting with "-" is refused)""",
	"after-demo-list": """python3 -I session-master-kit/master.py after-demo-list | after-demo-clear | demo-open [--any]   # demo-open: exit 0 while a demo is open, projects as for after-demo""",
	"q-add": """python3 -I session-master-kit/master.py q-add --title T [--newlines] [--topic LABEL [--new-topic]] [--approval [--all-pictures]] [--picture PATH ...] [--board B] [--where "x,y"] [--asked D] [--default a|TEXT] [--supersedes N] [--no-answer-needed] [--allow-trigger] [--] "QUESTION"   # a question offers two or more real one-click choices as (a) (b), or none; a confirmation or status update takes --no-answer-needed; docs/open-questions.md; 9.9.0: label each option (a), (b), … on its own line. --newlines expands \\n in the question; --supersedes N closes Q N as superseded
  Topic: REUSE a topic of the project (q-topic lists them); --new-topic only when none fits, never to reword one""",
	"q-picture": """python3 -I session-master-kit/master.py q-picture N PATH [PATH ...]  # attach pictures to an open question without sending a notification""",
	"q-edit": """python3 -I session-master-kit/master.py q-edit N [--newlines] [--title T] [--default D] [--project NAME] [--text "QUESTION"] [--picture PATH ...] [--add-picture PATH ...]  # edit supplied fields of an open question; --picture replaces its pictures, --add-picture adds; both count as new in this round""",
	"q-list": """python3 -I session-master-kit/master.py q-list [--all|--master] [--full] | q-asked N | q-answer N [--newlines] "ANSWER" [--date D] | q-done N [REASON] | q-said N "WORDS" (the author's answer typed in chat)  # on a master question q-show N of the closed question ends with "Closed: REASON"
                                               # q-list shows unhandled answers; use q-handled after acting on them
                                               # q-promises [--project NAME]: questions whose announced message no open task will send""",
	"q-handled": """python3 -I session-master-kit/master.py q-handled N[,N] [NOTE]   # acknowledge answers after acting on them; q-reply, q-write, q-reopen, q-handled, q-done and q-edit --text print and refuse (exit 1) an author message this session was not shown yet""",
	"q-reply": """python3 -I session-master-kit/master.py q-reply N [--newlines] [--project NAME] [--ask [--default a|TEXT]] [--picture PATH ...] [--clear-buttons] [--no-button-check WHY] [--no-answer-needed] [--allow-trigger] [--] "RESPONSE"  # --ask needs two or more real choices or none; --no-answer-needed: a confirmation or status update; --note: a plain message, the state stays (also answered and closed questions); --task links the tasks whose completion adds a message; --ask waits for the author's answer; --picture names pictures new in this round""",
	"q-reopen": """python3 -I session-master-kit/master.py q-reopen N [--newlines] [--default a|TEXT] [--no-answer-needed] [--picture PATH ...] ["MORE DETAILS?"]  # two or more real choices or none, or --no-answer-needed; ask the author again on the same number; --picture names pictures new in this round""",
	"q-write": """python3 -I session-master-kit/master.py q-write N [--replace] [--note] [--task N[,N]] [--newlines] [--ask] [--default a|TEXT] [--picture PATH ...] [--project NAME] [--clear-buttons] [--no-button-check WHY] [--no-answer-needed] [--allow-trigger] [--] "TEXT"  # to be answered: two or more real choices or none; a confirmation or status update: --no-answer-needed; one command to write into a question: reply when the author wrote last, reopen when answered or closed, edit while it waits for the author (only with --replace); prints the action it took""",
	"q-action": """python3 -I session-master-kit/master.py q-action N (--clear | --action 'LABEL' SCRIPT [ARGS...] [--action ...])   # master-only: the script buttons of a question in the dashboard; also as `--action ...` at the end of q-add and q-write
                                               # replaces the whole list. Stored: label, script path, arguments, SHA-256 of the script (bash, sh or Python, inside the question's project or the state folder, at most 100 kB; a changed script is refused until attached again)
                                               # the page runs it (one run at a time, Stop button); at its end one post from script-button and one line in the question's chat""",
	"q-topic": """python3 -I session-master-kit/master.py q-topic [--project NAME] | q-topic N "LABEL" [--new-topic] | q-topic --merge OLD NEW [--project NAME]  # list every topic ever used (questions, last use, two titles), set the topic of a question ("" removes it), or merge two existing topics of one project
  Topic: REUSE a topic of the project (q-topic lists them); --new-topic only when none fits, never to reword one""",
	"q-read": """python3 -I session-master-kit/master.py q-read N [--undo]  # mark the latest master message read or unread""",
	"q-merge": """python3 -I session-master-kit/master.py q-merge OPEN MERGED | q-split N [--title T] [--newlines] [--] "TEXT" | q-similar N [M "REASON" | M --remove]   # master-only. q-merge: question MERGED is closed as merged and read in OPEN (same project; no undo); tasks which waited for it wait for OPEN. q-split: a new question with the conversation of N and TEXT, asked of the author; N stays. q-similar: list the questions offered for a merge with N, or name one with a reason. Not listed: questions last updated more than 7 days before the oldest of N and its merged ones""",
	"q-show": """python3 -I session-master-kit/master.py q-show N [--full] | t-show N | q-history N | t-history N | t-reopen N | t-trace N [--md|--json] | ledger-stats | ledger-import   # 9.9.0: append-only ledger (docs/ledger.jsonl) is the source of truth; the .md files are views""",
	"state-rebuild": """python3 -I session-master-kit/master.py state-rebuild --to FOLDER   # write the state folder files back from the facts in the ledger (session totals, compactions, restarts, settings, daily refusals and savings) into FOLDER, which is new or empty and not the live state folder; messages are not recorded, so the inbox starts empty; lock and process list start empty. Before recording, keys, tokens, passwords and e-mail addresses were masked by pattern, and the values of the collecting process's variables with secret names exactly""",
	"ledger-copies": """python3 -I session-master-kit/master.py ledger-copies [--check | --restore OUT [--only KEY]]   # master-only: compare the ledger copy in every project folder with the ledger and add what is missing, then write the task and question lists of every project (setting tooling.project_history)
                                               # --check writes nothing and proves the copies; --restore writes a new ledger file OUT from all copies, or from the one of KEY""",
	"t-add": """python3 -I session-master-kit/master.py t-add --title T [--source S] [--only-provider P] [--on DEPENDENCIES | --after DEPENDENCIES] [--question N] "TASK\"  # --question, or a text naming exactly one question of the project, links the task and copies its topic""",
	"t-topic": """python3 -I session-master-kit/master.py t-topic N "LABEL" [--new-topic]  # set the topic of a task; "" removes it
  Topic: REUSE a topic of the project (q-topic lists them); --new-topic only when none fits, never to reword one""",
	"t-list": """python3 -I session-master-kit/master.py t-list [--all | --state open] [--full | --flat] [--paused | --active] [--no-prerelease] [--only-provider P] | t-status N "doing: ..." | t-done N[,N] "RESULT" [--checks TEXT] [--open TEXT] [--quiet-questions "why"] [--date D]
                                               # --active skips held tasks; --no-prerelease only skips DONE, PRE-RELEASE tasks. t-done closes selected tasks together.""",
	"t-amend": """python3 -I session-master-kit/master.py t-amend N "EXTRA INSTRUCTIONS"   # append to an open or paused task that is not started (original text kept); use it instead of a second t-add""",
	"t-pause": """python3 -I session-master-kit/master.py t-pause N[,N] [N ...] [REASON] | t-resume N[,N] [N ...] | t-pause --project NAME [REASON] | t-resume --project NAME   # PAUSED task state: stays open, skipped by the task loop. Several numbers: join with commas, or write them apart and quote a reason of two words or more""",
	"t-dep-done": """python3 -I session-master-kit/master.py t-dep-done N KEY   # close the author action in --on "author KEY TEXT" """,
	"t-block": """python3 -I session-master-kit/master.py t-block N --on "Q416,T271,version 11.5.0" [NOTE]   # also accepts agent JOB, date YYYY-MM-DD, author KEY TEXT. Use t-resume N to clear a wait.""",
	"t-prerelease": """python3 -I session-master-kit/master.py t-prerelease N [NOTE] | t-postrelease N [NOTE] | t-release [--project NAME | --all-projects] [--dry-run] [N[,N...]] [NOTE]   # t-prerelease and t-release take --quiet-questions "why"   # Close pre-release tasks and reopen post-release tasks in the current project by default. --dry-run previews both actions.""",
	"t-list-2": """python3 -I session-master-kit/master.py t-list|q-list|t-pause|t-resume ... --unassigned | t-project N[,N] NAME | t-project --unassigned NAME   # 10.10.0: entries without a project label""",
	"t-tokens": """python3 -I session-master-kit/master.py t-tokens N[,N] TOKENS [--seconds S] [--model M] [--agent A] [--kind K] [--note TEXT]   # 10.2.0: tokens + time
                                               # spent on a task (manual entry; split evenly over several tasks); t-list/t-history/ledger-stats/tokens show them""",
	"t-set": """python3 -I session-master-kit/master.py t-set N --category C | t-set N --only-provider P|none | t-set N --after DEPENDENCIES|none | t-provider-check --provider P N[,N] | t-spend N --usd X [--provider P] [--requests R] [--redos K]""",
	"t-link": """python3 -I session-master-kit/master.py t-link N [--q N[,N]] [--demo ID] [--review PATH]""",
	"fields": """python3 -I session-master-kit/master.py t-add|t-done|t-reopen|q-add|q-asked|q-answer ...   # optional ledger fields (views: "- Ledger:" line when present)
                                               # t-add --category C --batch ID; t-done --outcome O [--superseded-by N] [--duplicate-of N];
                                               # t-reopen N --reason R; q-add --task N[,N] --agent JOB --session NAME --model ID --source S --category C --blocks N
                                               # --batch ID; q-asked N --reason TEXT; q-answer N TEXT --type default-ok|option|free-text|superseded""",
	"report": """python3 -I session-master-kit/master.py report [--daily|--weekly|--monthly|--days D] [--by task|category|kind|model|provider|kit|activity|tool|file|questions|estimates] [--metric tokens|time|usd] [--top N] [--md]
                                               # 10.2.0: what consumes tokens / time / spend; trend vs the previous D days; --md writes a file
python3 -I session-master-kit/master.py report --baseline FROM..TO --current FROM..TO
                                               # Compare usage and context by kind over two UTC date ranges (exclusive ends).""",
	"brief": """python3 -I session-master-kit/master.py brief JOB [--provider P] [--model M] [--effort LEVEL] [--context-limit N|research|max|max-window] [--context-reason TEXT] [--model-reason TEXT] [--fable-reason TEXT] [--board B] [--from OWNER] [--no-register] [--continues JOB2[,JOB3]] [--task N[,N]] [--register-only | --write FILE | --out FILE] [--work-dir DIR | --no-work-dir] [--kind K[,K]] [--length short|long] [--copy [SOURCE] | --no-copy]   # Takes an open task number or creates a task for a new job label. Use the resulting tN-prefixed name for agent commands. Without --provider, recommend by kind and cached quota. --write FILE (alias --out FILE) writes the skeleton to FILE (never overwrites). --kind: the agent reads only the hard rules of these kinds
                                               # --copy: prepare or reuse the job's copy; SOURCE defaults to copies.source or the project. Config brief.auto_copy_kinds enables copies by kind with brief.auto_copy_max_bytes (default 2 GiB). --no-copy skips the automatic copy.
                                               # --context-limit: the job's hard context limit, required for top and deep models; research = the provider's research limit, max = model window - 34000.""",
	"brief-2": """python3 -I session-master-kit/master.py brief JOB --continue [--model M] [--effort LEVEL] [--context-limit N|research|max|max-window] [--context-reason TEXT] [--model-reason TEXT] [--provider P] [--kind K[,K]] [--from OWNER] [--task N[,N]] [--write FILE | --out FILE] [--no-register]   # the short brief of the agent that continues JOB after `STATUS: HANDOFF` (same status file, work folder, copy, tasks)""",
	"rules": """python3 -I session-master-kit/master.py rules [--project KEY] [--kind K[,K] | --area NAME[,NAME]] [--list]   # the hard rules for these kinds of job, word for word (tag `[for: art, board]` on a
                                               # rule or heading; kinds = task_categories); --list: one line per rule with its kinds; --project: that registered project's hard_rules file""",
	"brief-check": """python3 -I session-master-kit/master.py brief-check JOB [--file FILE]   # exit 1 for <placeholders>; warn about missing copies and Git blocked for agents""",
	"brief-launch": """python3 -I session-master-kit/master.py brief-launch JOB [--file FILE] [--provider P] [--length short|long]   # run brief-check, register a ready brief, print Agent input""",
	"disk-use": """python3 -I session-master-kit/master.py disk-use [--json]   # what deleting each job folder in .smk would free""",
	"outside": """python3 -I session-master-kit/master.py outside [--apply]   # work files outside .smk, by size; the plan of what may go (a closed job's unchanged copy and temporary folder), --apply deletes it (claimed master)""",
	"exclude-check": """python3 -I session-master-kit/master.py exclude-check   # is .smk out of backup, file index and editors; exit 1 when something is open""",
	"keep-list": """python3 -I session-master-kit/master.py keep-list [--names]   # 9.6.0: jobs no cleanup may delete (named in an OPEN question; status says NOT installed / ready to install / waiting)""",
	"close-status": """python3 -I session-master-kit/master.py close-status --all "REASON" [--min-hours 24] [--dry]   # 9.7.0: close every --list row quiet that long""",
	"close-status-2": """python3 -I session-master-kit/master.py close-status JOB "REASON" | close-status --list   # append a dated line + STATUS: DONE (claim/status-all --full show candidates)""",
	"q-note": """python3 -I session-master-kit/master.py q-note N[,N] | q-note N --picture PATH [--picture PATH ...]   # print demo turn-log text or attach pictures to one open question""",
	"code-agents": """python3 -I session-master-kit/master.py code-agents [FILE ...]   # 9.6.0: RUNNING agents whose status/brief names FILE (build-stale.py prints WAIT for them)""",
	"workflow": """python3 -I session-master-kit/master.py workflow [RUN N]   # list the workflow runs of the master's session, or name the task of one (master only)""",
	"status-all": """python3 -I session-master-kit/master.py status-all [--full]   # agents that need attention, blocked tasks, unhandled answers and counts of finished and unregistered reports
                                               # --full shows individual unregistered reports, handoffs and manual close suggestions""",
	"archive": """python3 -I session-master-kit/master.py archive AGENT... [--keep-dir]
python3 -I session-master-kit/master.py archive --orphaned-before YYYY-MM-DD [--keep-dir]
                                               # Archive hides agents but keeps their records visible in procs --all.
                                               # It may delete job work folders unless you use --keep-dir.""",
	"start-load": """python3 -I session-master-kit/master.py start-load [--agents] [--days N]    # 9.7.0: chars / ~tokens of every file loaded at session start (CLAUDE.md chain, handover, hard rules, skills, memory index) + total""",
	"handover-refresh": """python3 -I session-master-kit/master.py handover-refresh [--preview|--add-block] # generate sections or opt in to an automatic summary""",
	"archive-state": """python3 -I session-master-kit/master.py archive-state [--older-than DAYS] [--dry-run] [--only inbox,ledger,stats,procs,files]   # master-only: move old closed records into archive/""",
	"agent-hook": """python3 -I session-master-kit/master.py agent-hook   # PostToolUse hook on the Agent tool: auto agent-add (fails open)""",
	"stop-hook": """python3 -I session-master-kit/master.py stop-hook    # Stop hook: question to the user without a Q<n> -> reminder (fails open)""",
	"prompt-hook": """python3 -I session-master-kit/master.py prompt-hook  # 10.1.0: UserPromptSubmit hook: plugin on_prompt texts -> additionalContext (fails open)""",
	"post-hook": """python3 -I session-master-kit/master.py post-hook    # 10.1.0: PostToolUse hook: plugin on_post_tool + large-output nudge + optional auto-reindex (fails open)""",
	"session-hook": """python3 -I session-master-kit/master.py session-hook | event-hook   # 10.1.0: SessionStart hook / observe-only lifecycle events (PreCompact, PostCompact, SessionEnd ...) for plugins and compaction (fail open)""",
	"hook-status": """python3 -I session-master-kit/master.py hook-status [--host HOST] [--host-report FILE] [--json]
                                               # read-only comparison of project hooks with saved host trust and activity in the last 24 hours
                                               # FILE is JSON with hooks[] or result.data[].hooks[]. Match sourcePath (absolute), eventName, matcher and command.
                                               # Optional fields are enabled (boolean), trustStatus (trusted/untrusted) and lastObservedAt (UTC ending in Z).""",
	"lock-files": """python3 -I session-master-kit/master.py lock-files JOB PATH... [--session ID] | unlock-files JOB [PATH...] | file-locks   # 10.5.0: advisory file claims between agents; agent-done releases them""",
	"fence": """python3 -I session-master-kit/master.py fence   # 10.5.0: the current fencing token of the master lock""",
	"caffeine": """python3 -I session-master-kit/master.py caffeine [MINUTES|stop|status]   # keep-awake process of the master (one per project)""",
	"dashboard": """python3 -I session-master-kit/master.py dashboard [--port N] [--json]   # 10.5.0: web dashboard server; --json prints one snapshot and ends""",
	"after-demo-watch": """python3 -I session-master-kit/master.py after-demo-watch   # internal: the detached watcher that after-demo starts""",
	"version": """python3 -I session-master-kit/master.py version     # kit version (VERSION file; 9.3.0)""",
	"help": """python3 -I session-master-kit/master.py help [CMD]  # focused usage for one subcommand (avoids reading master.py)""",
	"plugin-api": """python3 -I session-master-kit/master.py plugin-api  # concise Plugin API cheat sheet (events, api.* methods, hooks)""",
	"stats": """python3 -I session-master-kit/master.py stats [show|record|backfill|summary [--days N]|daily [--days N] [--peak T]|brief|agent-tokens AGENT]   # 9.1.0: token statistics of sessions + agents (session-stats.py); no args = record + 3-line summary; `claim` and `agent-done` run it automatically""",
	"push-record": """python3 -I session-master-kit/master.py push-record HASH | push-check [--limit N]   # 10.10.0: daily push counter (ledger events; config push_limit_per_day, default 3, 0 = off); push-check exits 1 when the next push would exceed the limit""",
	"context-tune": """python3 -I session-master-kit/master.py context-tune [--json] [--dry-run] [--ledger FILE] [--apply PROVIDER:master|agent] [--apply-host | --apply-claude [--only ITEM[,ITEM]]] [--settings FILE]   # 10.9.0: recommended
                                               # context limit of the master and of the sub-agents, per provider, from the session statistics incl. the restart cost
                                               # (formula: context_tuning.py); nothing is applied on its own: --apply claude:agent makes one recommendation the limit;
                                               # --apply-host writes Claude Code's autoCompactWindow (master limit + 34000) and the chosen cache lifetimes; --apply-claude also the output style and the
                                               # built-in MCP server switches (--only windows,output-style,builtin-mcp picks items); `--history [N] [--provider P]` prints the compactions per kind and the trend""",
	"self-compact": """python3 -I session-master-kit/master.py self-compact --provider NAME --session ID [--tokens N | --done | --failed TEXT]
                                               # used by the Stop hook (Codex), the OpenCode plugin and the Copilot extension""",
	"self-compaction": """python3 -I session-master-kit/master.py self-compaction   # "on" or "off": the dashboard's "Self-compaction" switch (Context window panel), on unless switched off
# the prompt cache lasts 60 minutes: 50 quiet minutes are 10 minutes before it ends
python3 -I session-master-kit/master.py self-compaction --safety-net --session ID   # quiet seconds and smallest context of the compaction before the cache runs out, or "off\"""",
	"compact-ready": """python3 -I session-master-kit/master.py compact-ready [--json] [--self] [--transcript FILE]   # 10.10.0: READY / DEFERRED + reasons (running agents or processes,
                                               # unread inbox, stale handover, git merge in progress, recent activity) for the hard-limit compaction""",
	"copy": """python3 -I session-master-kit/master.py copy JOB [--source DIR] [--dest DIR] | copies [--overlap]   # 10.10.0: own local copy per agent (any
                                               # folder, no git; registry <state>/copies.json; config "copies": source, dir, test, ignore,
                                               # keep_both); --overlap: files changed in more than one open copy""",
	"copy-prewarm": """python3 -I session-master-kit/master.py copy-prewarm JOB... [--source DIR]
                                               # prepare copies using the final job names (e.g. t12-parser); brief JOB --copy reuses them.""",
	"copy-refresh": """python3 -I session-master-kit/master.py copy-refresh JOB [--target DIR] [--keep-both] [--write-markers]
                                               # brings the newer state of the target into an open copy and makes it the copy's base;
                                               # conflicts are listed and nothing is written, unless --write-markers""",
	"release-check": """python3 -I session-master-kit/master.py release-check [DIR] [--forbid TERM]...
                                               # developer checkout checks: version files, README, CHANGELOG, staged and unstaged diff whitespace;
                                               # repeat --forbid for case-insensitive literal terms in tracked and unignored text files. Git unavailable = SKIP and exit 1.""",
	"merge-copies": """python3 -I session-master-kit/master.py merge-copies JOB... [--target DIR] [--test CMD | --no-test] [--test-end] [--dry-run] [--force] [--keep-both] [--verbose] [--no-memory]
                                               # 10.10.0: each copy's changes -> three-way merge into the target, in order (no git);
                                               # tests after each; stops at the first conflict/failure; rerun = resume; no commit""",
	"merge-patches": """python3 -I session-master-kit/master.py merge-patches TARGET PATCH... [--forbid TERM]... [--dry-run]
                                               # apply unified text patches in order, compile touched Python files and check the
                                               # resulting diff for literal case-insensitive terms before writing the target;
                                               # takes `diff -ruN` patches; copies.keep_both files merge; --dry-run writes nothing
                                               # a patch with start versions (NAME.start/ beside NAME.patch) is merged three-way when its
                                               # hunks do not fit; a conflict writes nothing, --into NEWDIR writes markers for one agent""",
	"job-patch": """python3 -I session-master-kit/master.py job-patch base JOB SOURCE | make JOB [FILE.patch] | check JOB
                                               # a job's patch hand-over: `base` copies SOURCE to base/ and tree/ in the job's work
                                               # folder and records a fingerprint of base/; `make` writes the patch (-p1) and checks
                                               # it; merge-copies and agent-done refuse a changed base/ or a patch that is missing,
                                               # empty, does not apply to base/ or does not give tree/""",
	"merge-check": """python3 -I session-master-kit/master.py merge-check TARGET PATCH...
                                               # lines of the patches which TARGET lost (a report; the exit code is 0)""",
	"merge-memory": """python3 -I session-master-kit/master.py merge-memory list | show ID | forget ID | learn NEWDIR RESULT
                                               # learn: how the conflicts of `merge-patches --into NEWDIR` were solved in RESULT; an entry is
                                               # used only for exactly the same conflict""",
	"next": """python3 -I session-master-kit/master.py next show | add PATCH | reset
                                               # the next version: agent-done joins each finished patch; reset after an install""",
	"batch": """python3 -I session-master-kit/master.py batch [--project KEY] | batch add JOB [--task N[,N]] [--patch FILE] [--test CMD] [--urgent]
                                               # batch start --now | batch delay MINUTES [REASON] | batch run N [--again] | batch test N [--all]
                                               # batch review N | batch close N REASON | batch review N --done [JOB[=PLANTED/CAUGHT]...] [--accept "JOB=fault | why"]... | batch fault N [--grade GRADE] JOB PLACE TEXT | batch fault N --file FILE
                                               # GRADE: critical, major (default) or minor. Minor faults stay listed without holding a pass.
                                               # batch repair N | batch fixed N FAULT... | batch drop N FAULT REASON (not confirmed)
                                               # batch passed N [--full CMD] | batch install N | batch check JOB [--harmless ID REASON]
                                               # batch fit [PATCH...]: do the patch files (else the listed changes) fit the project and each
                                               # other, in which order; removed names another one uses. Exit 1: not all join
                                               # finished changes of a project are joined, tested and reviewed together; a batch starts
                                               # batch.quiet_minutes (10) after the last change while no coding agent works, at the
                                               # latest after batch.max_minutes (60). All but `batch`, `batch fit` and `batch check`: master only""",
	"finding": """python3 -I session-master-kit/master.py finding add FILE --job REVIEW_JOB [--change JOB] [--task N[,N]] [--by NAME] | finding verdict ID[,ID] accepted|rejected "REASON"
                                               # finding list [--task N] [--job JOB] [--without-verdict]; FILE: `CHANGE | fault or missing-test | PLACE | grade=GRADE | what is wrong` per line
                                               # (`-` = the job of --change). verdict: master only; every verdict is kept""",
	"gate": """python3 -I session-master-kit/master.py person-add NAME --role reader --project KEY[,KEY] --key-file FILE [--since YYYY-MM-DD] | person-list | person-off NAME
                                               # master only: read-only access for another person through ssh (off until a person is added)
python3 -I session-master-kit/master.py gate-log [--person NAME]   # who called what
python3 -I session-master-kit/master.py gate --person NAME         # started by sshd from the person's key line; reads SSH_ORIGINAL_COMMAND""",
	"query": """python3 -I session-master-kit/master.py query "SELECT ..." [--json | --csv] | query --views [--json]   # read-only SQL on a copy of the records
                                               # (views v_*, made at most once a minute); 5 s, 10,000 rows, 5 MB, one query per person""",
	"optimize": """python3 -I session-master-kit/master.py optimize [--list|--dry-run|--apply|--undo]  # system optimisations (config "system_optimisations", opt-in; applied at session start)""",
	"results": """python3 -I session-master-kit/master.py results [JOB] [--run N]     # list saved job results and dated runs, or show one run""",
	"recurring": """python3 -I session-master-kit/master.py recurring [list] | recurring dry-run [ID] | recurring run ID
                                               # opt-in recurring tasks of the task loop (config task_loop.recurring: id, cron, every_hours (at least 0.0833 = 5 minutes,
                                               # default 24) or window, text, project, priority, kind, ask_providers, mode, or presets "kit-enhancements", "question-review", "context-files"): list = last and next run; dry-run = what would be
                                               # added; run = add the task now (master-only). Preset "question-review" posts one inbox nudge
                                               # (open questions older than 24 h: close answered or obsolete ones with q-done N "reason");
                                               # preset "context-files" adds a daily task to shorten the files loaded in every session,
                                               # with their sizes in bytes and the change since its last run""",
	"daily-check": """python3 -I session-master-kit/master.py daily-check [--all] [--run]
                                               # the largest losses of the last 7 days (waits, repeated and slow runs, failed agent runs, repeated faults)
                                               # and at most three suggestions; --all: the whole table; --run (master only): ask them now. The task loop
                                               # does it once a day; config "daily_check": enabled, max, topic, thresholds, test_history, test_times""",
	"maintenance": """python3 -I session-master-kit/master.py maintenance [--dry-run] [--part NAME[,NAME]]
                                               # runs the maintenance parts now (hooks, archive including status closure, logs, temp, stale, health); the master's task loop
                                               # runs them once per interval; --dry-run lists what would be done and changes nothing;
                                               # config "maintenance": enabled, interval_hours (24), parts, limits; master-only unless --dry-run""",
	"wait-load": """python3 -I session-master-kit/master.py wait-load LIMIT   # wait until the one-minute load falls below LIMIT""",
	"heavy": """python3 -I session-master-kit/master.py heavy run [--what TEXT] [--minutes N] [--quiet] [--wait SECONDS | --no-wait] -- COMMAND...
                                               # runs a long test or benchmark in a machine-wide slot shared with the sessions of all projects:
                                               # waits for its turn (first come first served), passes the exit code on, 75 = not free in time;
                                               # one argument = a shell command line; --quiet: alone, and no agent starts of other projects""",
	"heavy-2": """python3 -I session-master-kit/master.py heavy start --what TEXT [--minutes N] [--quiet] [--wait SECONDS] | heavy end [ID] | heavy list [--json]
                                               # holds the slot for this session until `heavy end`; after twice its announced time (60 min) it may be taken""",
	"queue": """python3 -I session-master-kit/master.py queue add [--needs TAG,..] [--only M,..] [--tree DIR] [--out PATH,..] [--wait] [--background | --why-main TEXT] -- COMMAND...
                                               # queues a command for the machines of "machine": {"runners": [...]}; also queue status|show|log|wait|
                                               # cancel|finish ID CODE|retry|first|pause|resume|machines|test|start|stop
                  python3 -I session-master-kit/master.py queue agent JOB BRIEF --task N [--when LIST] [--provider P,..] [--base DIR] [...]   # master only: an
                                               # agent job that starts by itself when its conditions hold and there is room; all options: `queue agent`
                  python3 -I session-master-kit/master.py queue next "TEXT" --when LIST   # wakes the master once; LIST: T5, Q8=a, agent JOB, job N, date
                                               # ISO, version X.Y.Z, file PATH, patch FILE in DIR; also queue move|hold|release|status --agents""",
	"machine": """python3 -I session-master-kit/master.py machine [--json]   # live masters of all projects on this machine, their running agents and the heavy runs;
                                               # config "machine": max_heavy_runs (1), max_agents (0 = off), heavy_commands (regexes for the hook)""",
	"helper": """python3 -I session-master-kit/master.py helper status [--json] | helper ask [--backend auto|B] [--model M] [--timeout S] [--system TEXT] [--json] PROMPT|- | helper index [--docs] [--code] [--limit N]
                                               # 10.10.0: optional local helper LLM (Ollama-compatible, "helper_llm", on when a backend is available):
                                               # status + latencies, one chat answer (auto uses cached quota), embedding cache (helper_llm.py)""",
	"platform-check": """python3 -I session-master-kit/master.py platform-check   # v9: self-test of the OS helpers (locks, process table, keep-awake); exit 0 = OK""",
	"plugins": """python3 -I session-master-kit/master.py plugins [--check]   # 9.10.0: loaded/failed/disabled plugins (session-master-kit/plugins/*.py); --check: exit 1 on any problem""",
	"install": """python3 -I <kit checkout>/session-master-kit/master.py install PROJECT [--dry-run] [--prune]   # 10.0.0: install/upgrade into PROJECT/session-master-kit/ (keeps plugins/, briefs/, session-master-config.json); files that left the kit are listed, --prune moves them to the kit's side folder (INSTRUCTIONS "Side files")
                                               # install runs without prompting. Preview with --dry-run first. Use installer.py setup PROJECT for an interactive hook merge.
                                               # the installed kit is tested (--no-self-test skips it); a failure puts the previous version back.
                                               # exit 1 = failed, previous version back; 3 = incomplete
                                               # general tools come with it: session-master-kit/tools/README.md""",
	"scaffold": """python3 -I session-master-kit/master.py scaffold [--project KEY] [--dry-run]   # create the missing starter files of docs/ and tools/ (home, or a registered project); an existing file is never changed; install runs it for the installed project, claim names what is missing""",
	"kit-check": """python3 -I session-master-kit/master.py kit-check --self-test   # rerun the installation checks with a ten-minute limit
python3 -I session-master-kit/master.py kit-check | kit-restore PATH ... | --all [--dry-run]   # name kit files changed, missing or added since the install; put originals back (a changed file is saved in the kit's side folder first); own behaviour belongs in a plugin""",
	"migrate": """python3 -I session-master-kit/master.py migrate [--from DIR] [--update-settings] [--dry-run]   # 10.0.0: move an older install (tools/session-master/ or
                                               # a forked folder) here: plugins, briefs, config; thin forwarders at the old paths""",
	"text-4": """Works on macOS, Linux and Windows (Python 3.12+, stdlib only; an older python3 starts the command again with a 3.12+ one); all OS differences are in platform_compat.py.
Agents finish by writing `STATUS: DONE` (or `STATUS: FAILED <why>`) as the LAST line of their status file: procs/proc-wait/status-all
then mark them done ("DONE (status file)") like agent-done. `STATUS: HANDOFF` = stopped at the context limit: neither done nor
failed, the job stays open for its successor (brief JOB --continue).

Master-only (v8): the protected files (default handover, questions file, tasks file) and master.py's q-/t- writes.
Master-only (blocked for other sessions while the master's process lives):
  - Edit/Write of docs/handover.md; Bash commands that write it (>, sed -i, open(...,'w'), write)
  - Bash commands matching "master_only_commands" of the project config (unless they contain "private_marker")
Fails open: no lock, dead master, unreadable lock or any hook error -> allowed.
""",
}


def _help_text():
	"""The whole help text: all blocks in order."""
	return "\n".join(HELP.values())


def plugin_api_cheatsheet():
	"""Print a concise plugin API reference so agents never need to open the 245 KB master.py file."""
	print(f"""session-master-kit Plugin API {loader.PLUGIN_API_VERSION} (place *.py with `def register(api):` in {home.KIT_REL}/plugins/)

Registration methods on `api`:
  api.command(name, func, help="", args="", min_args=0)     # CLI subcommand: func(args_list) -> int|None
  api.on(event, func)                                       # lifecycle events except loop_tick
  api.on("loop_tick", func, interval_seconds=300)            # required positive whole seconds, first eligible tick then when due
  api.emit(event, payload=None, **fields)                   # fire custom event plugin.<name>.<event>
  api.hook_check(func)                                      # PreToolUse: func(tool, tool_input, data) -> ("deny"|"allow", reason) | None
  api.on_prompt(func)                                       # UserPromptSubmit: func(prompt, data) -> str | None
  api.on_post_tool(func)                                    # PostToolUse (observe): func(tool, tool_input, data)
  api.on_claim(func) / api.on_status(func)                  # 1-line summary printed on claim / status / status-all
  api.brief_pitfalls(func)                                  # func(job, model, board) -> str | list[str] added to brief
  api.config(default=None)                                  # plugin config block from session-master-config.json -> plugins.<name>
  api.state_dir / api.sqlite(filename="state.sqlite")         # isolated state folder / sqlite3 connection
  api.project_dir / api.kit_dir / api.state_root            # paths

Kit events (PLUGIN_EVENTS):
  {", ".join(loader.PLUGIN_EVENTS)}

CLI inspection:
  python3 -I {home.KIT_REL}/master.py plugins [--check]
  python3 -I {home.KIT_REL}/master.py help <subcommand>""")
	return 0
