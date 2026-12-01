"""Activity discovery and file output for downloads."""

# Copyright 2026 Garmin Ltd. or its subsidiaries.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import os
import tempfile
from collections.abc import Iterator, Sequence
from datetime import date
from pathlib import Path

import requests

from .client import GarminPersonalApiClient, JsonValue
from .errors import GarminPersonalApiError

_ACTIVITY_SEARCH_PAGE_SIZE = 20


def _discover_activity_ids(
    client: GarminPersonalApiClient, calendar_date: str | date
) -> list[str]:
    """Collect all unique activity IDs for a day before any ZIPs are downloaded."""
    activity_ids: list[str] = []
    seen: set[str] = set()
    start = 0
    while True:
        payload = client.search_activities(
            start=start,
            limit=_ACTIVITY_SEARCH_PAGE_SIZE,
            start_date=calendar_date,
            end_date=calendar_date,
        )
        records = _activity_search_records(payload, start=start)
        if not records:
            return activity_ids
        previous_count = len(activity_ids)
        for index, record in enumerate(records):
            context = f"record {index} at offset {start}"
            if not isinstance(record, dict):
                raise GarminPersonalApiError(f"Expected an activity object in {context}")
            value = record.get("activityId")
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                activity_id = str(value)
            elif isinstance(value, str) and value.isascii() and value.isdecimal():
                activity_id = value.lstrip("0")
            else:
                activity_id = ""
            if not activity_id:
                raise GarminPersonalApiError(
                    f"Expected a positive integer activityId in {context}"
                )
            if activity_id not in seen:
                seen.add(activity_id)
                activity_ids.append(activity_id)
        if len(activity_ids) == previous_count:
            raise GarminPersonalApiError(
                f"Activity search made no progress at offset {start}; "
                "the server returned only previously seen activity IDs"
            )
        start += len(records)


def _activity_search_records(payload: JsonValue, *, start: int) -> list[JsonValue]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("activities", "activityList"):
            if key in payload:
                records = payload[key]
                if isinstance(records, list):
                    return records
                break
    raise GarminPersonalApiError(f"Expected an activity list in search response at offset {start}")


def _download_activity_files(
    client: GarminPersonalApiClient,
    activity_ids: Sequence[str],
    directory: Path,
    *,
    overwrite: bool = False,
) -> Iterator[tuple[Path, int]]:
    """Download and publish one ZIP at a time from validated, unique IDs."""
    for activity_id in activity_ids:
        destination = directory / f"activity-{activity_id}.zip"
        try:
            content = client.download_activity(activity_id)
            saved = save_download(content, destination, overwrite=overwrite)
        except (GarminPersonalApiError, requests.RequestException, OSError) as exc:
            raise GarminPersonalApiError(
                f"Cannot download activity {activity_id} to {destination}: {exc}"
            ) from exc
        yield saved, len(content)
        del content


def save_download(content: bytes, destination: Path, *, overwrite: bool = False) -> Path:
    """Publish a complete file, without replacing an existing file unless requested."""
    destination = destination.expanduser()
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=destination.parent, prefix=f".{destination.name}.", delete=False
        ) as output:
            temporary = Path(output.name)
            output.write(content)
        if overwrite:
            temporary.replace(destination)
        else:
            # Linking publishes atomically and refuses even a dangling destination symlink.
            os.link(temporary, destination)
    except FileExistsError as exc:
        raise GarminPersonalApiError(
            f"File already exists: {destination}. Choose another path or allow overwrite."
        ) from exc
    except OSError as exc:
        raise GarminPersonalApiError(f"Cannot save {destination}: {exc}") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return destination
