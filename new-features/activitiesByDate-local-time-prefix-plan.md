# Plan: prefix activity-by-date ZIPs with local time, activity type, and device

Date: 2026-12-01  
Status: implemented and validated.

Contract clarification: inspection of representative activity JSON found
`activityTypeDTO.typeKey`, not the originally requested `metadataDTO.typekey`.
The user approved using `activityTypeDTO.typeKey` before implementation.

## Goal

Update the existing `gc-personal activity-download-bydate --date YYYY-MM-DD`
command so every downloaded activity ZIP includes its local start time and
activity type, plus a device name resolved through an optional CSV mapping:

```text
Before: activity-123456789.zip
After:  FR970_08-05-09_walking_activity-123456789.zip
```

The time component is exactly `HH-MM-SS_`, using a zero-padded 24-hour clock and the
activity's local start time, not its UTC time, download time, or laptop timezone.
Keep the activity ID to distinguish activities starting in the same second.
Append the activity-type prefix immediately after the time prefix, using the
activity JSON's exact `activityTypeDTO.typeKey` field (for example `walking_`).
Place the device prefix first, followed by the time and activity type.
The complete filename contract is `DEVICE_HH-MM-SS_TYPE_activity-ID.zip`.
The device prefix defaults to
`device_` if no mapping entry is found or no mapping file is supplied.

```shell
gc-personal activity-download-bydate --date 2026-08-24 --device-csv "C:\path\to\device.csv" -o .\downloads
```

This plan and the original date-download plan are both saved under `new-features`.

## Requirements

| ID | Requirement |
| --- | --- |
| REQ-001 | Prefix date-based download filenames with `HH-MM-SS_` from `startTimeLocal`. |
| REQ-002 | Preserve the local timestamp through paginated discovery and deduplicate by normalized activity ID. |
| REQ-003 | Use exactly the same computed filename for collision preflight, saving, and reporting. |
| REQ-004 | Preserve original ZIP bytes, overwrite/race protections, error handling, and all unrelated commands. |
| REQ-005 | Document the naming change, existing-file implications, and invalid-timestamp behavior. |
| REQ-006 | Include the activity type from `activityTypeDTO.typeKey` after the time prefix, with safe filename validation and explicit errors for unavailable metadata. |
| REQ-007 | Add optional `--device-csv PATH`, mapping `metadataDTO.deviceMetaDataDTO.deviceVersionPk` to the CSV name as the first prefix, with `device_` as the unmatched-device prefix. |

## Current implementation and technical context

Python 3.12+; use standard-library datetime parsing, dataclasses, and `csv`.
No new dependency, endpoint, or required batch-script argument is needed.
The new optional CLI flag is specific to `activity-download-bydate`.
If the search summary does not contain `activityTypeDTO.typeKey`, use the existing
`client.get_activity(activity_id)` endpoint wrapper to obtain the activity JSON;
this adds at most one details request per unique activity, not a new endpoint.

- [downloads.py](../src/garmin_personal_api/downloads.py):
  `_discover_activity_ids()` retains only IDs and discards activity metadata.
  `_download_activity_files()` builds `activity-ID.zip` separately.
- [cli.py](../src/garmin_personal_api/cli.py): the date-download branch also
  constructs `activity-ID.zip` for preflight checks.
- [test_downloads.py](../tests/test_downloads.py): discovery tests currently
  provide ID-only records and assert lists of strings.
- [test_download_bydate.py](../tests/test_download_bydate.py): batch and iterator
  tests assume unprefixed filenames.
- [test_cli.py](../tests/test_cli.py): contains parser/shared-session routing and
  single-download regressions.
- [README.md](../README.md): describes the current date-download naming scheme.

Reuse `save_download()` unchanged. Keep discovery complete before any ZIP request
or output-directory creation. No migration/transformation guidelines apply.

## Proposed behavior and edge-case policy

1. Read `startTimeLocal` from each search summary. Parse it as a complete ISO
   date/time with an explicit hour, minute, and second; support the Garmin
   space-separated and `T`-separated representations and optional fractional
   seconds. Reject date-only, time-only, missing, non-string, and impossible
   values rather than accepting permissive parser defaults.
2. Format the parsed hour/minute/second directly as `HH-MM-SS`. Discard fractional
   seconds without rounding. If an offset is present, preserve the represented
   local wall-clock time; never call timezone conversion.
3. Missing/invalid local timestamps produce a contextual `GarminPersonalApiError`
   identifying the activity and search offset before any ZIP is downloaded.
   Do not silently use `startTimeGMT`, midnight, or an unprefixed filename.
   This is a proposed strict policy, not existing behavior.
4. Preserve current first-seen ordering, raw-record pagination offsets, empty-page
   termination, supported response envelopes, and no-progress detection.
   Validate duplicate records too; identical IDs with conflicting local start
   timestamps should fail explicitly instead of selecting an arbitrary filename.
   Compare parsed local timestamps, not raw strings, so equivalent formatting
   does not count as a conflict.
5. Different IDs at the same second produce different filenames. Duplicate IDs
   still download once.
   The normalized activity type must also agree across duplicate metadata.
6. Pre-existing unprefixed files are not renamed, removed, or considered
   collisions with the new prefixed paths. A rerun may create a second copy
   alongside an old unprefixed ZIP. `--force` applies only to the exact new path.
7. Leave `activity-download ACTIVITY_ID`, its custom output/stdout behavior,
   interactive single-activity downloads, and the batch destination folder
   layout unchanged. The batch inherits the new filenames without editing.
8. Resolve `activityTypeDTO.typeKey` for each unique activity before preflight or ZIP
   downloads. First inspect the search summary; if the field is absent, obtain
   the full activity JSON using `get_activity()`. Cache the resolved type by ID
   during this operation so overlapping search pages do not repeat detail calls.
   Do not substitute `activityType.typeKey`, a display label, or a guessed type.
   Confirm the requested field's exact casing and availability against a
   representative response before implementation; if the service uses a
   different field, clarify the contract rather than silently switching sources.
9. Require a nonempty ASCII activity-type key composed of letters, digits,
   underscores, or hyphens, beginning with a letter or digit. Preserve the
   supplied key rather than silently changing its spelling. Reject whitespace,
   path separators, traversal components, control characters, and other unsafe
   filename characters with a contextual `GarminPersonalApiError`.
   Missing metadata after a details lookup, malformed metadata, conflicting
   types, and details-request failures stop the batch before ZIP downloads.
   Do not use an `unknown_` fallback.
10. Load `--device-csv PATH` once, before authentication or API calls. Read with
    `utf-8-sig` and `newline=""`; accept the supplied semicolon-delimited format
    and conventional comma-delimited CSV. Detect only these two delimiters from
    the header and require exactly the two named columns `key` and `name`.
    Trim headers and values, skip empty lines, and reject malformed rows, empty
    keys/names, extra columns, and duplicate normalized keys explicitly. An
    unreadable or malformed explicitly selected CSV is an error, not a reason
    to silently use defaults. A header-only valid CSV is an empty mapping.
11. Normalize CSV keys and JSON `deviceVersionPk` values to positive decimal
    strings so integer `1021846` matches CSV key `1021846`. Reject invalid keys
    in the CSV; absent, null, or unsupported activity device keys are unmatched
    and use `device_`, never Python dictionary/list stringification.
    Resolve device metadata from the same cached full activity JSON used for
    type resolution when needed; at most one details request per unique ID
    should serve both fields. With no CSV supplied, use `device_` without
    making a details request solely to obtain a device key.
12. Preserve CSV device-name case (for example `FR970` versus `edge840`) and
    apply the same safe ASCII component validation as activity-type keys.
    Invalid mapped names fail explicitly; do not silently rewrite names.
    Store the resolved device name in the typed activity record so preflight
    and saving use precisely the same filename. Conflicting device metadata
    for duplicate IDs is an explicit error. A failed details request remains
    an API failure, not an unmatched-device fallback.

## Implementation phases and tasks

### P1: Preserve validated local metadata during discovery

Requirements: REQ-001, REQ-002, REQ-004, REQ-006, REQ-007.

- [x] T001 [Plan:P1] In `src/garmin_personal_api/downloads.py`, introduce one private frozen dataclass holding the normalized ID, parsed local start datetime, validated activity-type key, and resolved device name, with a single computed filename property. Add strict timestamp/type/name parsers producing contextual `GarminPersonalApiError` failures.
- [x] T002 [Plan:P1] Rename `_discover_activity_ids()` to `_discover_activities()` in `src/garmin_personal_api/downloads.py` and update its callers/imports in `src/garmin_personal_api/cli.py` and `tests/test_downloads.py`. Return typed records, validate timestamps, and detect conflicting duplicate metadata while preserving pagination invariants.
- [x] T007 [Plan:P1] In `src/garmin_personal_api/downloads.py`, resolve the approved `activityTypeDTO.typeKey` field from search records or the existing `client.get_activity()` wrapper when absent. Verify the response contract, validate metadata, reuse one resolved type per unique ID, and reject conflicting duplicate types before file output.
- [x] T008 [Plan:P1] In `src/garmin_personal_api/downloads.py`, add a strict two-column device CSV loader and resolve `metadataDTO.deviceMetaDataDTO.deviceVersionPk` against its normalized keys. Share cached activity details with type resolution, retain case-sensitive mapped names, and use the literal name component `device` when unmatched or when the option is omitted.

### P2: Wire the shared filename into preflight and download

Requirements: REQ-001, REQ-003, REQ-004, REQ-006, REQ-007.

- [x] T003 [Plan:P2] Update `_download_activity_files()` in `src/garmin_personal_api/downloads.py` to consume typed activity records, call `download_activity()` with the record's ID, and save using its computed filename; retain sequential byte handling and contextual errors.
- [x] T004 [Plan:P2] Update the date-download branch in `src/garmin_personal_api/cli.py` to use the same record filename for every preflight destination. Keep saved-path reporting, atomic publication, counts, exit codes, and empty-result behavior unchanged.
- [x] T009 [Plan:P2] In `src/garmin_personal_api/cli.py`, register optional `--device-csv PATH` only on the date-download parser, load/validate the mapping before authentication, and pass it to discovery. Report explicit file/content errors using existing CLI error handling without token acquisition or network calls.

### P3: Document and validate the naming contract

Requirements: REQ-001 through REQ-007.

- [x] T005 [Plan:P3] Update `README.md` date-download examples and filename documentation, including local time, activity type, fractional-second truncation, missing metadata errors, additional details requests when needed, and coexistence with old unprefixed or time-only-prefixed ZIPs. Keep the existing single-download naming documentation unchanged.
- [x] T006 [Plan:P3] Validate the acceptance criteria below using existing tooling; update fixtures/assertions in `tests/test_downloads.py`, `tests/test_download_bydate.py`, and directly affected `tests/test_cli.py` cases to carry representative local timestamps and `activityTypeDTO.typeKey` values. Retain all existing error-path and compatibility coverage.
- [x] T010 [Plan:P3] Extend `README.md` and the existing download/CLI tests with `--device-csv`, semicolon/comma examples, exact device metadata path, name preservation, malformed/unreadable file errors, cached details reuse, and unmatched/omitted-file fallback cases. Use synthetic CSV fixtures; do not commit the user's external mapping file.

Dependencies: P2 depends on P1; P3 validates P1/P2. Do not retain an unused
ID-only discovery wrapper or introduce a second filename formatter.

## Acceptance criteria and validation

- `startTimeLocal = "2026-08-24 08:05:09"`, `activityTypeDTO.typeKey = "walking"`,
  ID `123`, and device key `1021846` mapped to `FR970` yield exactly
  `FR970_08-05-09_walking_activity-123.zip`.
- Device key `1022202` mapped to `edge840` preserves that exact lowercase name.
  An unknown/missing key or omitted CSV yields
  `device_08-05-09_walking_activity-123.zip`.
- Semicolon and comma CSVs, optional UTF-8 BOM, normalized integer/string keys,
  whitespace trimming, and header-only files behave as documented. Duplicate
  keys, malformed rows, unsafe names, missing files, and invalid headers fail
  explicitly before authentication.
- Device/type metadata share at most one details fetch per unique activity,
  including across overlapping pages; a details failure does not silently fall
  back to `device_`.
- Type keys such as `trail_running` retain their spelling. Absent type metadata
  triggers at most one details request per unique ID; present valid summary
  metadata needs no details request. Duplicate records do not multiply requests.
- Missing/invalid type metadata, conflicting types, unsafe filename values,
  incorrect field casing, and details HTTP/network failures produce explicit
  errors before any ZIP request or output-directory creation.
- Midnight and end-of-day values yield `00-00-00_` and `23-59-59_`.
- ISO `T` separators, fractional seconds, and explicit offsets preserve local
  hour/minute/second; differing `startTimeGMT` or machine timezone has no effect.
- Missing, malformed, impossible, and date-only timestamps fail before any
  downloads or output-directory creation; errors identify the affected record.
- Equivalent timestamp strings for duplicate IDs deduplicate; conflicting local
  timestamps fail explicitly. Different IDs in the same second both save.
- The 45-activity paginated scenario saves exactly 45 correctly prefixed ZIPs
  with unchanged bytes and existing query parameters/offsets.
- Exact prefixed-path collisions fail during preflight without `--force`;
  forced replacement, concurrent collisions, and partial failures preserve
  existing guarantees. Old unprefixed files remain unchanged.
- Empty results, stdout/stderr separation, quiet logging, and authenticated
  session reuse remain unchanged.
- Existing single-activity CLI and interactive download filenames remain unchanged.

Run focused discovery/batch tests first, then directly affected CLI cases and
Ruff/Pyright using the repository's existing configuration. Broaden validation
only as needed. Historical Windows baseline failures are documented in
[the previous plan](./activitiesByDate-plan.md); compare actual
outcomes rather than assuming every failure is pre-existing.

### Supplied CSV read check

Read-only parsing was performed on the user's external `device.csv` sample.
It has semicolon-separated `key;name` headers and two valid entries:
`1022202 -> edge840` and `1021846 -> FR970`. Both lookups and an unmatched-key
fallback to `device_` passed using Python's standard-library CSV reader.
The input file was not modified or copied into the repository.

The implemented CSV loader was also checked read-only against the supplied
file: both expected lookups and the unmatched-key fallback passed.

Implementation was authorized separately after planning. No installation
update, real-server call, commit, or backup synchronization was performed
as part of this implementation.

## Requirement mapping

| Requirement | Plan items | Expected completion evidence |
| --- | --- | --- |
| REQ-001 | P1, P2, P3 | Typed local time, exact filename property, documented examples |
| REQ-002 | P1, P3 | Metadata-preserving discovery, duplicate and pagination checks |
| REQ-003 | P2, P3 | Preflight and saver both consume the same filename property |
| REQ-004 | P1, P2, P3 | Existing save helper and unchanged single-download behavior |
| REQ-005 | P3 | README compatibility and error-policy documentation |
| REQ-006 | P1, P2, P3 | Exact metadata field resolution, safe type validation, shared filename and request-count checks |
| REQ-007 | P1, P2, P3 | Optional CSV parser, device-key lookup, shared details cache, fallback and filename checks |

Seven requirements mapped to ten completed tasks.

## Implementation validation

- Focused filename, CSV, metadata, pagination, and CLI tests: 183 passed.
- Full regression suite: 392 passed, 8 failed, 2 skipped. The failures match
  the documented Windows baseline: symlink privileges, six timestamp-zero
  refresh/key-source tests, and an escaped filesystem-path assertion.
  The two skips are POSIX permission-mode tests.
- Ruff passed for both changed application modules and all three changed
  test modules. Pyright reported zero errors for the application changes.
- Pylance syntax checks passed for both application modules; resolved
  discovery and download-iterator call sites are signature-compatible.
- The production CSV loader read the supplied external file successfully;
  mapped names and the unmatched-key fallback were verified without modifying it.
- The 45-activity batch preserves ZIP bytes and pagination offsets.
  Exact filenames, collision preflight, forced/racing writes, partial failures,
  detail-request caching, and unchanged single-activity behavior are covered.
