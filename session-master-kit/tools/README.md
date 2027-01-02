# Tools of the kit

General scripts that come with the kit. Call them as `python3 -I session-master-kit/tools/NAME.py`; each one has `--help`.
They work on the project that holds this kit, run on Python 3.12+ with the standard library, and print a `SKIP:` line where the
system cannot do the job.

| tool | what it does | settings | needs |
|---|---|---|---|
| `cmd-log.py` | what every session and agent ran, and which permission prompts reached the user | `plugins.cmd_log.folder` | plugin `plugins/cmd_log.py` for the command log |
| `plugins/project_checks.py` | project checks, one setting each: protected places, release gate, broken links, loose and large files, line ends and more; off unless set | `plugins.project_checks` | - |
| `plugins/master_orchestrate.py` | keeps the master session to delegation, `inline` can refuse long inline programs, `master-allow` is the urgent exception (PLUGINS.md 4.4.1); switched on in new projects | `plugins.master_orchestrate` | - |
| `move-files.py` | moves files of a project and corrects the references to them; `undo` puts them back | none (`--root`, `--map`) | - |
| `dedupe.py` | identical files become copy-on-write clones of one file; dry run unless `--write` | `dedupe.folders`, `dedupe.skip` | macOS with APFS |
| `keep-awake.py` | keeps the computer awake for some hours | none | caffeinate, systemd-inhibit or the Windows API via Python |
| `ci-logs.py` | GitHub Actions results and logs, and waiting for the runs of a commit | `ci_repo` | network; `GH_TOKEN` for logs |

## Settings
In the configuration file of the project (`session-master.json` or `session-master-config.json`):

```json
{
  "ci_repo": "owner/name",
  "dedupe": {"folders": ["build-copies"], "skip": ["keep-me"]},
  "plugins": {"files": ["session-master-kit/tools/plugins/cmd_log.py"], "cmd_log": {"folder": "~/logs/commands"}}
}
```

Relative folders are relative to the project. The log folder holds the full commands: keep it outside the repository.
To log the permission prompts too, add a PermissionRequest hook to the host settings (Claude Code):

```json
{"hooks": {"PermissionRequest": [{"matcher": "", "hooks": [{"type": "command",
  "command": "python3 -I \"$CLAUDE_PROJECT_DIR/session-master-kit/tools/cmd-log.py\" perm"}]}]}}
```

## Own behaviour
Do not edit these files: they are kit files. An upgrade installs the kit's own version again, after saving a changed one and naming
it in its output (`master.py kit-check`, `kit-restore`). Own behaviour goes into a plugin in `session-master-kit/plugins/`
(PLUGINS.md of the kit sources):

- before a tool runs: `api.hook_check(f)` sees the shell command of every session and agent and can refuse it;
- after it: `api.on_post_tool(f)`;
- own arguments or extra steps: `api.command(name, f)` adds a `master.py` command that calls the tool;
- own values: the settings above.

A plugin cannot change what happens inside a tool, and sees no run started from a terminal or a scheduler of the system.
An own script that needs only this project goes into the project's `tools/` folder under its own name.
