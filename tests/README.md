# Running the test packs

Keywords: run-packs.py, smoke, integration, coverage, tmpfs, run-parallel.py

Run `python3 -I -X utf8 tests/run-packs.py --smoke` (on Windows `python`) for the fast CI checks. Without options the runner runs the smoke and default packs. Add `--integration` to include the manual checks. `--pack NAME` runs one pack and `--jobs N` sets the number of Python test workers. For example, run `tests/run-packs.py --integration --jobs 8` on an eight-thread machine.

The default budget follows available CPUs and process affinity, capped at 12 on Unix and 8 on Windows. Use a lower number on a busy machine. With one worker the packs run in sequence. With multiple workers smoke can run alongside the file tests. When both larger packs run, default gets a third of the slots (at least one) and integration gets the remainder. The shell checks and smoke have their own lightweight supervisors. Integration waits for both other packs before starting the checks in `SOLO`. The parent writes pack history once, in selection order, when the checkout already owns its state directory.

Agent work directories (`SMK_AGENT_WORK` or a checkout under `agents/JOB/`) allow two full default or integration pack starts per worker. Set `SMK_ALLOW_FULL_PACKS=1` to override the limit. On macOS, integration and all-module coverage in a worker require `SMK_ALLOW_MAC_FULL=1`. Full coverage with one worker requires `SMK_ALLOW_SERIAL_COVERAGE=1`. Targeted default checks and smoke remain available.

On a shared Unix host set `SMK_TEST_MAX_LOAD` to a positive one-minute load threshold to hold new test starts while the host is busy. Running checks finish normally. The wait counts toward the outer pack timeout.

A file in `tests/default` can also run on its own (`python3 -I tests/default/FILE.py`). Importing the shared helper `tests/kit.py`, from a script of any name, drops the caller's state, project and index folder variables and gives the run its own home, so it never writes into live state (a default file run directly gets its own temporary folder too). A child of an isolated process keeps the folders its parent gave it. A script that must see the caller's real state sets `sys.SMK_TEST_USES_REAL_STATE = True` before the import; only `run-packs.py` does. Every default file imports the helper (directly or through `ledger_fixture` or `windows_fixture`) before any kit module; `test-kit-parallel-test-runner.py` checks this.

## RAM-backed temporary storage

Add `--tmpfs` to `tests/run-packs.py`, `tests/run-parallel.py` or `tests/integration/run.py` to opt into RAM storage for test runs. For example, `tests/run-packs.py --pack default --tmpfs --jobs 4` puts the shell fixtures, Python sandboxes and their temporary files on the same RAM-backed storage. The pack supervisor shares one allocation across its child packs.

On Linux, the runner first looks for a writable, executable tmpfs with at least 256 MiB free at the normal temporary directory, `/tmp` or `/dev/shm`. Docker and Podman can provide one at container startup with `--tmpfs /tmp:rw,exec,size=2g`. If needed, the runner attempts a private 2 GiB tmpfs mount using its current privileges. It removes its private directories and unmounts its own mount on exit.

On macOS, `--tmpfs` requests a private 2 GiB RAM disk using `hdiutil` and `diskutil`. The runner detaches the disk when its workers finish, including after interruption. On either platform, if setup fails, a warning is printed and the run continues using the normal temporary directory. Results requested with `--out` stay in the supplied directory. Ensure sufficient free RAM for the worker budget and fixtures.

## Repeat a result

- `python3 -I tests/integration/run.py --list` prints the public names.
- `python3 -I tests/integration/run.py --jobs 1 --only project_layouts,hook_providers,ledger_equal --json` runs the comparisons in sequence. Supply a local reference checkout in `SMK_OLD_KIT`. Set `SMK_REFERENCE_KIT` for the dashboard comparison. Use the same reference and project for both runs.
- `python3 -I tests/run-parallel.py --jobs 2 --only test-kit-doc-search.py,test-kit-code-search.py` runs selected default files. Use `--windows` on Windows. Use `--pack default` on the launcher to include the shell checks on Unix.
- Compare integration JSON by name and status, and default logs by file and status. Text results arrive as each unit completes. A failing part fails the entire check or file. The JSON order follows discovery. An explicit integration timeout applies to each independent worker invocation.

Each independent check runs with private home, temporary files and state. Browser topic results share a single browser visit per mode. Layout comparisons keep their original command sequence within each layout. Each ledger replay keeps all writes in order, snapshots the files and then executes all reads. The parent compares the two full replays. Keep checks with tight wall-clock assertions or a contiguous port range in `tests/integration/run.py`'s `SOLO` map with a reason. Reserve ephemeral loopback ports with `kit.free_port()`. Keep waits for negative assertions long enough to observe the condition.

## Update the schedule

The runners use measured seconds in `tests/timings.json` as hints. To refresh them, capture complete text logs with one worker per pack, run `python3 -I tests/save-timings.py DEFAULT_LOG INTEGRATION_LOG` and review its JSON before replacing the timing file. A single combined text log works too. Missing estimates leave checks enabled. Only output from passing checks is used. Keep the file free of machine paths and test details.

For an independent unittest file, register its part count in `SHARDS` and set `load_tests = tkit.load_shard` before the unittest entry point. Verify that the union of the parts has exactly the original cases, including skips. Keep dependent steps in the same part. The serial file runner ignores sharding.

## Release precheck

Use the same immutable candidate on each device. Give each device its own writable temporary directory, working copy, state and logs. Limit the pool to that device's capacity. Two guests on one host share its resource limit. Keep them sequential if they use the same device lock.

1. Start the local `tests/run-packs.py --integration`, an independent Linux coverage run and a Windows `tests/run-packs.py --smoke` run together. Keep any additional platform checks required for the release. A local-only run can use `bash tests/coverage.sh --jobs 8 --min 85 --modules all` to run all three packs under coverage. To measure coverage during the regular pack runs instead, so that no test runs twice, start each pack with `bash tests/coverage.sh --collect DIR -- COMMAND` (one DIR per pack) and combine them with `bash tests/coverage.sh --report DIR1,DIR2 --min 85 --modules all`. Avoid concurrent full runs on one machine because the timing checks require an idle machine.
2. Coverage uses an existing Coverage.py interpreter from `SMK_COVERAGE` or PATH. The wrapper creates a private temporary Python environment without pip, starts coverage in each subprocess and combines the data after all workers exit. Missing coverage prints a skip notice. For a custom command put its own worker flags after `--`. A time limit, missing result, failed combine or below-threshold row requires investigation.
3. Wait for every leg and inspect its summary and skips before accepting the candidate. Keep coverage totals and module rows with the per-device test logs. Repeat failed checks with one worker and the same fixtures.

For matching pack lists on multiple devices, `python3 -I tests/preflight.py run --out RESULTS --pack smoke --pack default --jobs 4 --device-runner '["REMOTE_WRAPPER","linux"]' --device-runner '["REMOTE_WRAPPER","windows"]'` starts one independent lane per wrapper alongside local checks. Replace the example prefixes with trusted commands. Each receives one extra pack name and must relay the target's pack summary and exit code. Exit 77 means unavailable. Each lane has its own logs and receipts. The legacy `--runner` may share the local device and runs sequentially. Resume reuses verified local passes only.

