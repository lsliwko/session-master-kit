# compact-on-request

Claude Code mod: when an answer of the main session ends with the exact last line `[[compact now]]`, the session compacts itself, the same as typing `/compact`. It does nothing for sub-agents, stopped turns, quoted markers or a context below 100,000 tokens, and nothing while the setting "Self-compaction" (dashboard, Context window panel; on by default) is off: it asks `python3 -I session-master-kit/master.py self-compaction` at the project root. With the setting on, the session holding the master claim also gets one silent hint when its context crosses 75 % of its hard limit (not below 100,000 tokens), and its hard-limit reminder names the marker instead of asking for `/compact`. If a new turn has already started, it tries again when that turn ends; the setting is read again before that. A waiting request is dropped when the session is compacted some other way or the turn is stopped.

After the compaction it sends one short prompt ("go on with the open next step"), because a compacted session otherwise waits for the user. A compaction the user or the token limit started gets no such prompt. The unit tests cover only the direct call, not the queued `/compact`.

In a terminal it uses the mod interface's own call; in a session run by an SDK host (editor extension, `-p`) that call is refused, so it queues `/compact` instead. Claude Code records it as `manual`.

The kit installer puts it in `.claude/skills/compact-on-request/` of a project next to the Claude handover skill and updates that copy (Claude Code skips it in an untrusted folder). The kit counts Claude Code as supported where this copy is there (`plugin.json` with its name, `hooks/hooks.json`, `hooks/register.ts`); it cannot tell that a folder is untrusted, so there the switch reads as supported and the marker does nothing. Test: `claude plugin test <this folder>`.

## Other providers

The kit makes the call for Codex, OpenCode and Copilot CLI (`../smk-self-compact/`, INSTRUCTIONS.md); the others have none.
A waiting request is dropped when the turn is stopped or another compaction comes first.

| Provider | Can a program start a compact? | How |
|---|---|---|
| Codex 0.177.3 | yes | app server request `thread/compact/start`; the session must run through that app server |
| OpenCode 2.5.1 | yes | `POST /api/session/{sessionID}/compact` on its server |
| Kimi 2.10.1 | yes | `POST /api/v1/sessions/{session_id}:compact` on its server (`kimi web`) |
| Copilot CLI 1.0.125 | yes, experimental | `session.rpc.history.compact()` from an extension |
| Gemini CLI | no | its ACP server has six commands, `/compress` is not one of them; an `AfterAgent` hook can only clear the history |
| Kiro 3.10.3 | probably | the program holds a `compact` command for its ACP server (`_kiro.dev/commands/execute`); the docs do not say so |
| Cursor | no | `preCompact` only watches; a `stop` hook can only send a new message |
| Aider 0.86.2 | not needed | shortens its history itself (`--max-chat-history-tokens`); no compact command |
| Antigravity's own agent | no | six hook events, none starts a compaction |
| Devin Desktop / Windsurf | no | hooks only report a compaction |
| Cline 3.0.3 | no call found | `/compact` works only when typed; the program calls it internally |
| Ollama | does not apply | a model server; the program that uses it holds the conversation |

### Providers without a call: typing the command

- Terminal programs (Gemini CLI, Cursor, Cline, Kiro): typing would be possible when the kit starts the program in a pseudo terminal of its own; then it can type `/compact` or `/compress` into exactly that program. In a sign-in menu Enter chooses an entry, so type only when the program is known to wait at an empty prompt (its stop hook fired, no menu, no draft).
- Gemini CLI, second way: write the handover, then its `AfterAgent` hook answers `clearContext: true` (documented, not tried).
- Chat panels in an editor window (Antigravity's own agent, Devin Desktop, Cursor's editor): no. Key presses go to whatever window is in front.
