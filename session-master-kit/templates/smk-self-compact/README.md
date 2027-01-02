# Self-compaction: what compacts itself, per provider

Keywords: compact marker, context window, mod, extension, plugin, stop hook

One folder per provider which needs a file of the kit in the project. The installer copies it with the provider's handover skill
(dashboard switch "Self-compaction", `master.py self-compaction`; details in INSTRUCTIONS.md).

| Provider | Can a program start a compaction? | How |
|---|---|---|
| Claude Code | yes | the mod in `compact-on-request/`, installed as `.claude/skills/compact-on-request/` |
| Codex | yes | no file in the project: the kit's stop hook asks the app server (`thread/compact/start`) |
| OpenCode | yes | the plugin in `opencode/`, installed as `.opencode/plugins/smk-self-compact/` |
| Copilot CLI | yes | the extension in `copilot/`, installed as `.github/extensions/smk-self-compact/` (requires experimental features, enabled extensions, folder trust and launch approval) |
| Antigravity (Gemini) | no | their agents offer no way for a program to start a compaction: impossible |
