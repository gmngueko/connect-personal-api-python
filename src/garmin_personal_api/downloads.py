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

import csv
import os
import re
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import requests

from .client import GarminPersonalApiClient, JsonValue
from .errors import GarminPersonalApiError

_ACTIVITY_SEARCH_PAGE_SIZE = 20


@dataclass(frozen=True)
class _Activity:
    activity_id: str
    start_time_local: datetime
    type_key: str
    device_name: str

    @property
    def filename(self) -> str:
        time = self.start_time_local.strftime("%H-%M-%S")
        return f"{self.device_name}_{time}_{self.type_key}_activity-{self.activity_id}.zip"


def _positive_id(value: object) -> str | None:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return str(value)
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        return value.lstrip("0") or None
    return None


def _filename_component(value: object, *, context: str) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", value) is None:
        raise GarminPersonalApiError(f"Expected a safe ASCII filename component for {context}")
    return value


def _local_start(value: JsonValue, *, context: str) -> datetime:
    if isinstance(value, str) and re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}:[0-9]{2}"
        r"(?:\.[0-9]+)?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])?", value
    ):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            pass
    raise GarminPersonalApiError(f"Expected a complete valid startTimeLocal for {context}")


def _load_device_csv(path: Path) -> dict[str, str]:
    mapping: dict[str, str] = {}
    try:
        with path.expanduser().open(encoding="utf-8-sig", newline="") as source:
            header = source.readline()
            delimiter = csv.Sniffer().sniff(header, delimiters=";,").delimiter
            source.seek(0)
            reader = csv.reader(source, delimiter=delimiter, strict=True)
            columns = [part.strip() for part in next(reader)]
            if sorted(columns) != ["key", "name"]:
                raise GarminPersonalApiError(
                    f"Expected exactly key/name columns in device CSV {path}"
                )
            for row in reader:
                if not row:
                    continue
                context = f"device CSV {path}, line {reader.line_num}"
                if len(row) != 2:
                    raise GarminPersonalApiError(f"Expected exactly two values in {context}")
                values = dict(zip(columns, (part.strip() for part in row), strict=True))
                key = _positive_id(values["key"])
                if key is None:
                    raise GarminPersonalApiError(f"Expected a positive integer key in {context}")
                if key in mapping:
                    raise GarminPersonalApiError(f"Duplicate device key {key} in {context}")
                mapping[key] = _filename_component(values["name"], context=context)
    except (OSError, UnicodeError, csv.Error) as exc:
        raise GarminPersonalApiError(f"Cannot read device CSV {path}: {exc}") from exc
    return mapping


def _type_key(record: dict[str, JsonValue], *, context: str) -> str | None:
    if "activityTypeDTO" not in record:
        return None
    activity_type = record["activityTypeDTO"]
    if not isinstance(activity_type, dict):
        raise GarminPersonalApiError(f"Expected activityTypeDTO object for {context}")
    if "typeKey" not in activity_type:
        return None
    return _filename_component(
        activity_type["typeKey"], context=f"activityTypeDTO.typeKey for {context}"
    )


def _device_key(record: dict[str, JsonValue]) -> tuple[bool, str | None]:
    value: JsonValue = record
    for key in ("metadataDTO", "deviceMetaDataDTO", "deviceVersionPk"):
        if not isinstance(value, dict):
            return True, None
        if key not in value:
            return False, None
        value = value[key]
    return True, _positive_id(value)


def _discover_activities(
    client: GarminPersonalApiClient,
    calendar_date: str | date,
    *,
    device_names: Mapping[str, str] | None = None,
) -> list[_Activity]:
    """Validate all unique activity metadata before downloading any ZIPs."""
    activities: dict[str, _Activity] = {}
    details_cache: dict[str, dict[str, JsonValue]] = {}
    device_keys: dict[str, str | None] = {}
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
            return list(activities.values())
        previous_count = len(activities)
        for index, record in enumerate(records):
            context = f"record {index} at offset {start}"
            if not isinstance(record, dict):
                raise GarminPersonalApiError(f"Expected an activity object in {context}")
            activity_id = _positive_id(record.get("activityId"))
            if not activity_id:
                raise GarminPersonalApiError(
                    f"Expected a positive integer activityId in {context}"
                )
            context = f"activity {activity_id}, {context}"
            local_start = _local_start(record.get("startTimeLocal"), context=context)
            previous = activities.get(activity_id)
            type_key = _type_key(record, context=context)
            has_device, device_key = _device_key(record)
            if previous is not None:
                if type_key is None:
                    type_key = previous.type_key
                if not has_device:
                    device_key = device_keys[activity_id]
            if type_key is None or (
                device_names is not None and not has_device and previous is None
            ):
                if activity_id not in details_cache:
                    try:
                        details = client.get_activity(activity_id)
                    except (GarminPersonalApiError, requests.RequestException) as exc:
                        raise GarminPersonalApiError(
                            f"Cannot retrieve metadata for {context}: {exc}"
                        ) from exc
                    if not isinstance(details, dict):
                        raise GarminPersonalApiError(
                            f"Expected activity details object for {context}"
                        )
                    details_cache[activity_id] = details
                details = details_cache[activity_id]
                if type_key is None:
                    type_key = _type_key(details, context=context)
                if not has_device:
                    _, device_key = _device_key(details)
            if type_key is None:
                raise GarminPersonalApiError(f"Missing activityTypeDTO.typeKey for {context}")
            device_name = (
                device_names.get(device_key, "device")
                if device_names is not None and device_key is not None else "device"
            )
            activity = _Activity(activity_id, local_start, type_key, device_name)
            if previous is not None and (
                previous.start_time_local.isoformat() != local_start.isoformat()
                or previous.type_key != type_key
                or device_keys[activity_id] != device_key
            ):
                raise GarminPersonalApiError(f"Conflicting duplicate metadata for {context}")
            activities[activity_id] = activity
            device_keys[activity_id] = device_key
        if len(activities) == previous_count:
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
    activities: Sequence[_Activity],
    directory: Path,
    *,
    overwrite: bool = False,
) -> Iterator[tuple[Path, int]]:
    """Download and publish one ZIP at a time from validated activity metadata."""
    for activity in activities:
        activity_id = activity.activity_id
        destination = directory / activity.filename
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
