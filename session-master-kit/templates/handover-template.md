# Handover template (docs/handover.md: <= ~60 lines / 5k chars; it is loaded into EVERY session and agent)

`master.py claim` and `master.py handover-age` print `HANDOVER TOO BIG` over the limit (config `"handover": {"max_lines": 60, "max_chars": 5000}`).
Rules: replace, never append history. Done items = one line each; older than today = delete (they live in the todo file's AUDIT lines,
status files and the topic docs). Never the only copy of a rule. Details go into the topic doc, one pointer line here.
`master.py handover-refresh` generates Running, Waiting and Next. The master maintains the other sections. Copy the block below and fill each placeholder.

```
# Handover (rewrite after every major change)

Updated: YYYY-MM-DD HH:MM by master <session> (context Nk). Other sessions: <idle/closable>.
Open work = `master.py t-list` + `master.py q-list` (author turns) + `master.py q-list --master` (master turns); todo file via `python3 -I session-master-kit/todo-open.py`.

## Running
- <process/agent, owner, status file, what to do when it ends> (or "Nothing")

## Done since last handover (one line each, checked by the master)
- <what; files; check run>

## Stopped / on hold
- <job: why, resume recipe doc>

## Waiting
- <open questions and tasks on hold>

## Next
1. ...

## Pitfalls (only live ones)
- ...
```
