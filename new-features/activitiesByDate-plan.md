# Implementation plan: activity-download-bydate

## Goal and scope

Add a direct CLI command that downloads one original ZIP file for every activity
on a date selected with `--date`:

```shell
gc-personal activity-download-bydate --date 2026-08-24
```

Implementation status: P1-P4 are complete. The CLI now discovers all matching
activities, checks destinations, downloads each ZIP sequentially, and reports
success or partial failure. Documentation and feature acceptance checks are
complete, with the pre-existing Windows validation limits recorded below.

The user request is the feature specification. Additional behavior below is
proposed explicitly so implementation does not need to invent defaults.

## Requirements and proposed command contract

| ID | Requirement |
| --- | --- |
| REQ-001 | Expose the exact command `activity-download-bydate` with `--date YYYY-MM-DD`. |
| REQ-002 | Retrieve every matching activity across all result pages, without activity-type filters or a user-visible total limit. |
| REQ-003 | Download each unique activity once as its own `activity-ID.zip`, preserving the original ZIP bytes. |
| REQ-004 | Preserve existing files by default; support an output directory and explicit overwrite. |
| REQ-005 | Report empty results, successful saves, and failures clearly, with meaningful exit codes. |
| REQ-006 | Reuse existing authentication, HTTP, and file-publication behavior without changing existing commands or interactive menus. |

Proposed options:

```shell
gc-personal activity-download-bydate --date 2026-08-24
gc-personal activity-download-bydate --date 2026-08-24 -o .\downloads
gc-personal activity-download-bydate --date 2026-08-24 -o .\downloads --force
gc-personal --api-key-file .\garmin-key.txt --quiet activity-download-bydate --date 2026-08-24
```

- Require `--date` explicitly. Unlike existing daily JSON commands, do not
  default this multi-file download operation to today.
- Validate a real calendar date in exact `YYYY-MM-DD` form before authentication
  or network access. Missing or invalid arguments use argparse's exit code `2`.
- Interpret the date using the activity-search API's calendar-day semantics,
  not the computer's timezone or a newly introduced UTC conversion.
- `-o DIR` / `--output DIR` selects a directory, defaulting to the current
  directory. Create missing parents when there are files to save; reject an
  existing non-directory path.
- Reject `-o -`: multiple independent ZIPs cannot share binary stdout.
- `--force` replaces existing ZIPs using the existing atomic save helper.
  Without it, an existing destination is an error, not a silently skipped file.
- Do not add a combined archive, ZIP extraction, date range, interactive action,
  concurrency, retries, or a new public client endpoint wrapper.

## Existing implementation and constraints

- [commands.py](../src/garmin_personal_api/commands.py) defines endpoint
  `CommandSpec` entries shared by CLI execution and interactive discovery.
  The new command is a workflow over multiple calls, not one endpoint wrapper.
- [cli.py](../src/garmin_personal_api/cli.py) builds parsers, authenticates once,
  executes direct commands, and reports errors to stderr. Its existing
  single-download branch expects one activity ID and one `bytes` result.
- [client.py](../src/garmin_personal_api/client.py) already provides
  `search_activities(start, limit, start_date, end_date)` and
  `download_activity(activity_id)`. Search defaults to only 20 results.
- [downloads.py](../src/garmin_personal_api/downloads.py) provides
  `save_download()`, which publishes complete files atomically and refuses
  replacement unless requested.
- [interactive.py](../src/garmin_personal_api/interactive.py) recognizes activity
  lists directly or under `activities` / `activityList`. Its private
  `_activity_records()` silently drops malformed records or returns an empty
  list for unsupported payloads; do not reuse that behavior for bulk downloads.
- [pyproject.toml](../pyproject.toml) declares Python 3.12+, requests, pytest,
  Ruff, and Pyright. No new dependency is needed.

Follow the existing typed code, error classes, request logging, and byte-preserving
download behavior. No migration guidelines or architecture artifacts are required
for this additive CLI workflow.

## Implementation steps and task breakdown

### P1: Register and validate the command

Requirements: REQ-001, REQ-004, REQ-006.

- [x] T001 [Plan:P1] In `src/garmin_personal_api/commands.py`, define a workflow command-name constant alongside `TOKEN_REFRESH_COMMAND`; do not add a misleading endpoint `CommandSpec`.
- [x] T002 [Plan:P1] In `src/garmin_personal_api/cli.py`, register a dedicated subparser with required `--date`, directory-valued `-o` / `--output`, and `--force`. Add command-local strict date validation and reject `-o -` before authentication.
- [x] T003 [Plan:P1] Update `src/garmin_personal_api/cli.py` routing so the workflow is recognized before any `COMMANDS_BY_NAME` lookup. Keep it out of the existing single-ZIP and JSON result branches, while sharing key resolution, token acquisition, client lifetime, timeout, and error handling.

P1 validation:

- All 18 new parser/help/routing cases pass in `tests/test_cli.py`.
- CLI regression checks: 122 passed and 8 failed in total. The same 8 failures
  reproduce with the unchanged HEAD CLI on Windows (symlink privileges,
  timestamp-zero conversion, and path escaping in a filesystem-error assertion).
- Ruff passes for the changed Python files. Pyright passes for the changed
  application modules; the repository-wide check reports 4 existing Windows
  `termios` / `tty` diagnostics in the unchanged `interactive.py`.
- At the end of P1, no pagination or ZIP-saving workflow had been implemented.

### P2: Discover every matching activity

Requirements: REQ-002, REQ-003, REQ-005.

- [x] T004 [Plan:P2] In `src/garmin_personal_api/downloads.py`, add an internal, typed discovery helper using the existing client. Request `start_date=date` and `end_date=date`, a fixed internal page size of 20, and an initial offset of zero. Do not send activity-type filters.
- [x] T005 [Plan:P2] Normalize supported search payloads strictly: accept a list, or an object containing a list under `activities` or `activityList`. Reject unexpected shapes, non-object records, and missing or invalid IDs with `GarminPersonalApiError`; never treat malformed data as an empty successful result.
- [x] T006 [Plan:P2] Advance the offset by the raw record count and continue until an empty page, including after a short nonempty page. Normalize positive integer IDs, deduplicate across pages, and preserve first-seen order. A nonempty page containing no new IDs must raise an explicit pagination/no-progress error rather than loop forever or report complete success.

Discover and validate the full ID list before downloading. This keeps malformed
later pages from causing an apparently complete partial download. Retain IDs,
not ZIP payloads, in memory.

The [official Personal API Swagger documentation](https://developer.garmin.com/gc-developer-program/personal/swagger-docs/)
confirms that `start` is a zero-based offset, `startDate` / `endDate` are inclusive
and based on each activity's local start time, and an empty array means no more
matching results. The helper uses both date filters without timezone conversion.

P2 validation includes complete 45-ID discovery, exact page-size multiples,
short/overlapping pages, supported envelopes, malformed records/IDs, no-progress
errors, and unchanged HTTP/network/JSON exceptions. IDs are normalized to
positive decimal strings and returned in first-seen order.

A read-only live check also passed for a representative day selected from the
latest available activity: same-day inclusion, local-date filtering, offset
behavior, and unique-ID discovery. No activity details, IDs, dates, or credentials
were printed or saved, and no ZIP download was requested. Large multi-page
coverage uses deterministic HTTP doubles rather than depending on account data.

Verification: 50 discovery tests and 119 related client/CLI tests pass. Ruff and
Pyright pass for the changed application code; Ruff also passes for the new
tests. The test module follows the existing HTTP-double pattern and is excluded
from the repository's normal Pyright scope, like the other test modules.

### P3: Save the ZIPs and report the outcome

Requirements: REQ-003, REQ-004, REQ-005, REQ-006.

- [x] T007 [Plan:P3] In `src/garmin_personal_api/downloads.py`, add an internal iterator that consumes the validated unique IDs and, one at a time, calls `client.download_activity()` followed by `save_download()`. Yield the saved path and byte count for CLI reporting; do not accumulate all ZIP bytes.
- [x] T008 [Plan:P3] In `src/garmin_personal_api/cli.py`, validate/create the destination directory and preflight known destination collisions before downloading, then consume the iterator. Keep `save_download()`'s overwrite protection authoritative for races and dangling symlinks.
- [x] T009 [Plan:P3] In `src/garmin_personal_api/cli.py`, print each saved file and a final count to stderr. Empty results print `No activities found for YYYY-MM-DD.` and exit `0` without creating a directory. Complete success exits `0`; API, network, malformed-response, or filesystem failures exit `1`.
- [x] T010 [Plan:P3] Preserve fail-fast behavior: stop at the first failure, identify the affected activity/path where applicable, report how many files were saved, and retain already completed ZIPs. Do not claim completion, silently skip errors, roll back completed files, or introduce automatic token refresh/retries.

Successful file downloads leave stdout empty, matching `activity-download`.
`--quiet` suppresses request logs, not save/error messages. Per-request timeout
behavior remains unchanged; there is no new total-operation timeout.

P3 verification:

- Added 18 integration/iterator tests covering a 45-ZIP batch, default/nested
  directories, empty results, overwrite preflight, `--force`, directory collisions,
  authentication errors, malformed discovery, request-log suppression, HTTP and
  network failures, write failures, concurrent collisions, and lazy consumption.
- All 144 discovery/client/download integration tests and 120 CLI regression
  cases pass. The 10 excluded CLI cases are the previously documented Windows
  failures and their parameterized siblings; no existing test was weakened.
- The dangling-symlink preflight test simulates `lstat` for portability; the
  existing real-symlink test still requires Windows symlink privileges.
- Ruff and changed-application Pyright checks pass.
- A live CLI run saved all discovered ZIPs for a representative day, passed ZIP
  integrity checks, and refused an unforced rerun without changing files.
  Temporary downloads were deleted; credentials and activity details were not
  printed. No remote data was modified.

### P4: Document and verify compatibility

Requirements: REQ-001 through REQ-006.

- [x] T011 [Plan:P4] Update `README.md` CLI examples and download documentation with required date syntax, directory output, pagination, filenames, overwrite behavior, empty results, and partial-failure semantics. Explain that this is a composite CLI command, not a new HTTP endpoint.
- [x] T012 [Plan:P4] Validate the acceptance checklist below with the existing HTTP doubles and CLI fixtures in `tests/test_cli.py` and `tests/helpers.py`; retain existing single-download, JSON-command, authentication, and interactive behavior. No real credentials or network access are required.

### P4 acceptance evidence and validation limits

| Acceptance area | Evidence |
| --- | --- |
| Command/help, required canonical date, no binary stdout | `test_cli.py` parser, help, and early-rejection cases |
| 45 ZIPs and complete discovery before downloads | `test_batch_downloads_all_zips` checks exact filenames, bytes, offsets, filters, and call order |
| Exact multiples, short/overlapping pages, unique IDs | `test_downloads.py` plus end-to-end batch tests for all three response shapes |
| Repeated pages and malformed results | Discovery validation and CLI failure-before-download cases |
| Empty result, default/nested directory | CLI success and no-directory-creation cases |
| Existing files, force, directory/write failures | Preflight, overwrite, mkdir, write, and concurrent-collision cases |
| Partial failure and authentication failure | Completed files preserved, saved count reported, no later ZIP requests |
| stdout/stderr, quiet and normal request logs | Assertions cover package child loggers as well as root package logger |
| Existing commands and interactive behavior | Full repository suite run; no application code changed in P4 |

Added six final end-to-end cases and strengthened the existing quiet-log test.
All 92 feature-specific cases pass. The full suite reports **301 passed,
8 failed, 2 skipped**. The eight failures match the baseline recorded in P1:
one real-symlink privilege failure, six Windows timestamp-zero failures in
refresh/key-precedence tests, and one Windows escaped-path assertion failure.
Both skips are existing POSIX-only file-mode checks.

Repository-wide Ruff passes. Pyright passes for all feature application modules;
the full repository check still reports four pre-existing `termios` / `tty`
diagnostics in `interactive.py` on Windows. The portable dangling-symlink
preflight simulation passes, but the existing real-symlink check cannot run
successfully without the necessary Windows privilege.

Feature acceptance is complete with these explicit baseline exceptions; this
is not a claim that the entire repository suite is green. No unrelated fixes,
new dependencies, real-server requests, or credential reads were needed in P4.

Dependencies: P2 depends on the agreed command contract in P1; P3 depends on P1
and P2; P4 follows completed integration. Do not change `client.py` or
`interactive.py` unless implementation reveals a directly related necessity.

## Acceptance and validation checklist

These criteria are verified by the evidence above, subject to the stated
platform limitations:

- The exact command appears in top-level help; command help describes `--date`,
  directory output, and `--force`. No activity ID is required.
- Missing dates, impossible dates, noncanonical date strings, and binary stdout
  requests fail before authentication.
- For 45 unique matching records across pages of 20, 20, 5, and 0, save exactly
  45 byte-identical ZIPs; verify offsets `0`, `20`, `40`, and `45`, with the same
  date in both search filters for every request.
- Verify an exact multiple of the page size, a short page followed by more
  records, overlapping pages, and a repeated/non-progressing page.
- Each supported payload shape works; malformed payloads and IDs fail explicitly
  without being reported as no activities.
- An empty result succeeds with an explicit message, no downloads, no ZIPs,
  and no newly created output directory.
- Directory selection/creation works; file-as-directory, permission failures,
  existing ZIPs, dangling symlinks, and `--force` follow the stated contract.
- Mid-batch HTTP/write failure returns `1`, reports the saved count, preserves
  complete earlier ZIPs, leaves no partial output file, and does not request
  later ZIPs. Authentication failure also returns `1` without downloading.
- Stdout stays empty; stderr contains progress/errors; request logging respects
  `--quiet`. One authenticated client session serves the whole operation.
- Existing `activity-download` file/stdout behavior and the interactive menu
  are unchanged.

Use the existing environment and tooling. Start with the focused existing CLI
checks, then run broader checks as needed after the workflow is integrated:

```shell
pytest tests/test_cli.py -k download
ruff check src/garmin_personal_api/cli.py src/garmin_personal_api/commands.py src/garmin_personal_api/downloads.py
pyright
pytest tests/test_cli.py tests/test_client.py
```

The acceptance cases use the repository's existing pytest tooling and HTTP
doubles; no new test framework is added.

## Requirement mapping

| Requirement | Plan items | Expected implementation evidence |
| --- | --- | --- |
| REQ-001 | P1, P4 | Dedicated parser, help, and README examples |
| REQ-002 | P2, P4 | Complete date-filtered pagination and boundary verification |
| REQ-003 | P2, P3, P4 | Unique validated IDs and one original ZIP per activity |
| REQ-004 | P1, P3, P4 | Directory handling and existing atomic save helper |
| REQ-005 | P2, P3, P4 | Strict response validation, stderr reporting, and exit codes |
| REQ-006 | P1, P3, P4 | Shared authenticated session and unchanged existing surfaces |

All six requirements are covered by twelve implementation tasks. Proposed
defaults are documented above; P1-P4 have been implemented and verified with the
documented baseline exceptions.
