# Changelog

All versions were developed and tested with Claude Code on macOS, 1–2 December 2026.

## v6 (2 December 2026)
- **Keep-awake.** `master.py caffeine [MINUTES|stop|status]` keeps the Mac awake while work is going on. Every master action renews it to one hour, so the Mac may sleep again an hour after the last action. `MASTER_NO_CAFFEINE=1` turns the auto-renew off.

## v5 (2 December 2026)
- **After-demo queue.** `after-demo "cmd"` queues commands that one detached watcher runs once the open demo or app has closed.
- **Open-questions file.** `q-add`, `q-list`, `q-asked` and `q-answer` keep unanswered questions for the user in `docs/open-questions.md`, with the next one to ask.
- **Brief generator.** `brief JOB` fills in the brief template with the hard-rules line, status file, own cache, earlier status files and known pitfalls.
- **Build staleness check.** `build-stale.py` reports whether sources are newer than the last build.

## v4 (2 December 2026)
- **Debounced batching.** Related user messages wait 20 seconds, and each new related message resets that group's timer, so they reach an agent as one message. Unrelated messages form their own groups; stop and cancel messages go out at once.

## v3 (2 December 2026)
- **Token savings.** Model tiering, one owner agent per job while its history stays under about 150k tokens, numbers before pictures, short HOW TO sections, and a fixed six-line report.
- **Token ledger.** `agent-done --tokens` records each finished agent; `tokens` shows totals by kind and model and the biggest agents.

## v2 (2 December 2026)
- **Correctness of delegated work.** A hard-rules file every agent must read, enforced by `agent-brief-hook.py`; a brief template with the user's words verbatim, acceptance checks and a judgement-calls section; master re-checks; and a reviewer agent for risky jobs.
- **Optional install gate.** `write-gate-hook.py` allows writes into important output folders only through the project's install script.

## v1 (1 December 2026)
- **Master session.** The newest session claims a master lock; older sessions finish their own work, report and go idle. If no master is alive, the youngest live session is elected.
- **Durable inbox** for reports and questions from older sessions.
- **Process and agent registry** with orphan and quiet detection.
- **Hook** that keeps protected files and master-only commands to the master.
- **`session-procs.sh`** to list what a session still has running before it is closed.
