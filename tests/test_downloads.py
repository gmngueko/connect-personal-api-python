"""Tests for date-filtered activity discovery."""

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

from collections.abc import Callable
from datetime import date
from pathlib import Path

import pytest
import requests

from garmin_personal_api import GarminPersonalApiClient, GarminPersonalApiError, HttpError
from garmin_personal_api.client import JsonValue
from garmin_personal_api.downloads import _discover_activities, _load_device_csv

from .helpers import StubSession, make_response

CALENDAR_DATE = "2026-08-24"


def _summary(activity_id: JsonValue) -> dict[str, JsonValue]:
    return {
        "activityId": activity_id,
        "startTimeLocal": "2026-08-24 08:05:09",
        "activityTypeDTO": {"typeKey": "walking"},
    }


def _client_with_pages(
    monkeypatch: pytest.MonkeyPatch, pages: list[JsonValue]
) -> tuple[GarminPersonalApiClient, StubSession]:
    responses = iter(make_response(page) for page in pages)
    session = StubSession()
    monkeypatch.setattr(session, "_response_for", lambda url: next(responses))
    return GarminPersonalApiClient("token", session=session), session


@pytest.mark.parametrize("count", [0, 20, 40, 45])
@pytest.mark.parametrize("calendar_date", [CALENDAR_DATE, date(2026, 8, 24)])
def test_discovery_fetches_all_pages(
    count: int, calendar_date: str | date, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    pages: list[JsonValue] = [
        [_summary(n) for n in range(start, min(start + 20, count + 1))]
        for start in range(1, count + 1, 20)
    ]
    pages.append([])
    client, session = _client_with_pages(monkeypatch, pages)

    assert [a.activity_id for a in _discover_activities(client, calendar_date)] == [
        str(n) for n in range(1, count + 1)
    ]
    offsets = [*range(0, count, 20), count]
    assert len(session.calls) == len(offsets)
    for (method, url, kwargs), offset in zip(session.calls, offsets, strict=True):
        assert method == "GET"
        assert url.endswith("/activitylist-service/activities/search/activities")
        assert kwargs["params"] == {
            "start": offset, "limit": 20,
            "startDate": CALENDAR_DATE, "endDate": CALENDAR_DATE,
        }
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "wrap",
    [lambda records: records, lambda records: {"activities": records},
     lambda records: {"activityList": records}],
    ids=["list", "activities", "activityList"],
)
def test_discovery_supported_payload_shapes(
    wrap: Callable[[JsonValue], JsonValue], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = _client_with_pages(
        monkeypatch, [wrap([_summary(123)]), wrap([])]
    )
    assert [a.activity_id for a in _discover_activities(client, CALENDAR_DATE)] == ["123"]


def test_discovery_short_overlapping_pages_preserve_order_and_use_raw_offsets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, session = _client_with_pages(
        monkeypatch,
        [
            [_summary("0003"), _summary(1), _summary("3")],
            [_summary("01"), _summary(2)],
            [_summary("4")],
            [],
        ],
    )
    assert [a.activity_id for a in _discover_activities(client, CALENDAR_DATE)] == [
        "3", "1", "2", "4",
    ]
    assert [call[2]["params"]["start"] for call in session.calls] == [0, 3, 5, 6]


@pytest.mark.parametrize(
    "payload",
    [None, {}, "invalid", 3, False, {"activities": None},
     {"activities": {}}, {"activityList": "invalid"}, [None], [123], [[]]],
)
def test_discovery_rejects_malformed_pages(
    payload: JsonValue, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, session = _client_with_pages(monkeypatch, [payload])
    with pytest.raises(GarminPersonalApiError, match="offset 0"):
        _discover_activities(client, CALENDAR_DATE)
    assert len(session.calls) == 1


@pytest.mark.parametrize(
    "activity_id",
    [None, True, False, 0, -1, 1.0, "", "0", "000", "-1", "+1", " 1", "1 ",
     "1.0", "abc", "../file", "\uff11\uff12\uff13", [], {}],
)
def test_discovery_rejects_invalid_ids(
    activity_id: JsonValue, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = _client_with_pages(monkeypatch, [[{"activityId": activity_id}]])
    with pytest.raises(GarminPersonalApiError, match="activityId.*offset 0"):
        _discover_activities(client, CALENDAR_DATE)


def test_discovery_rejects_missing_id_on_later_page(monkeypatch: pytest.MonkeyPatch) -> None:
    client, session = _client_with_pages(monkeypatch, [[_summary(1)], [{}]])
    with pytest.raises(GarminPersonalApiError, match="activityId.*offset 1"):
        _discover_activities(client, CALENDAR_DATE)
    assert len(session.calls) == 2


def test_discovery_rejects_nonprogressing_page(monkeypatch: pytest.MonkeyPatch) -> None:
    client, session = _client_with_pages(
        monkeypatch, [[_summary(1)], [_summary("01"), _summary(1)]]
    )
    with pytest.raises(GarminPersonalApiError, match="no progress.*offset 1"):
        _discover_activities(client, CALENDAR_DATE)
    assert len(session.calls) == 2


@pytest.mark.parametrize("status", [401, 429, 500])
def test_discovery_preserves_http_errors(status: int) -> None:
    session = StubSession(make_response({"error": "failed"}, status_code=status))
    client = GarminPersonalApiClient("token", session=session)
    with pytest.raises(HttpError) as raised:
        _discover_activities(client, CALENDAR_DATE)
    assert raised.value.status_code == status
    assert len(session.calls) == 1


@pytest.mark.parametrize(
    "failure", [requests.Timeout("timed out"), requests.ConnectionError("connection failed")]
)
def test_discovery_preserves_network_errors(
    failure: requests.RequestException, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = GarminPersonalApiClient("token", session=StubSession())

    def fail(**kwargs: object) -> JsonValue:
        raise failure

    monkeypatch.setattr(client, "search_activities", fail)
    with pytest.raises(type(failure)) as raised:
        _discover_activities(client, CALENDAR_DATE)
    assert raised.value is failure


def test_discovery_preserves_invalid_json_errors() -> None:
    client = GarminPersonalApiClient(
        "token", session=StubSession(make_response(None, raw_text="{invalid"))
    )
    with pytest.raises(requests.exceptions.JSONDecodeError):
        _discover_activities(client, CALENDAR_DATE)


@pytest.mark.parametrize(
    ("timestamp", "time"),
    [
        ("2026-08-24 08:05:09", "08-05-09"),
        ("2026-08-24T00:00:00", "00-00-00"),
        ("2026-08-24T23:59:59.999999", "23-59-59"),
        ("2026-08-24T08:05:09.123+05:30", "08-05-09"),
        ("2026-08-24T08:05:09-07:00", "08-05-09"),
        ("2026-08-24T08:05:09Z", "08-05-09"),
    ],
)
def test_local_filename_preserves_wall_clock(
    timestamp: str, time: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = _summary("00123")
    record.update(startTimeLocal=timestamp, startTimeGMT="2026-08-24T18:00:00")
    record["activityTypeDTO"] = {"typeKey": "trail_running"}
    record["metadataDTO"] = {"deviceMetaDataDTO": {"deviceVersionPk": 1021846}}
    client, session = _client_with_pages(monkeypatch, [[record], []])
    activities = _discover_activities(client, CALENDAR_DATE, device_names={"1021846": "FR970"})
    assert activities[0].filename == f"FR970_{time}_trail_running_activity-123.zip"
    assert len(session.calls) == 2


@pytest.mark.parametrize(
    "timestamp",
    [None, 123, True, "", "2026-08-24", "08:05:09", "2026-08-24T08:05",
     "2026-02-29 08:05:09", "2026-08-24T24:00:00", "2026-08-24T08:05:60",
     "2026-08-24X08:05:09", "2026-08-24T08:05:09+05:99", " 2026-08-24T08:05:09"],
)
def test_discovery_rejects_invalid_local_timestamp(
    timestamp: JsonValue, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = _summary(123)
    record["startTimeLocal"] = timestamp
    client, session = _client_with_pages(monkeypatch, [[record]])
    with pytest.raises(GarminPersonalApiError, match="startTimeLocal.*activity 123.*offset 0"):
        _discover_activities(client, CALENDAR_DATE)
    assert len(session.calls) == 1


@pytest.mark.parametrize("type_key", [None, "", "../walking", "a/b", "a\\b", "_walk",
                                     "walk run", "walk\n", "\u00e9", 1, []])
def test_discovery_rejects_unsafe_type_keys(
    type_key: JsonValue, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = _summary(123)
    record["activityTypeDTO"] = {"typeKey": type_key}
    client, session = _client_with_pages(monkeypatch, [[record]])
    with pytest.raises(GarminPersonalApiError, match="typeKey.*activity 123"):
        _discover_activities(client, CALENDAR_DATE)
    assert len(session.calls) == 1


@pytest.mark.parametrize("field", ["time", "type", "device", "same-instant-different-local"])
def test_discovery_rejects_conflicting_duplicates(
    field: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _summary(123)
    first["metadataDTO"] = {"deviceMetaDataDTO": {"deviceVersionPk": 1}}
    other = dict(first)
    if field == "time":
        other["startTimeLocal"] = "2026-08-24T08:05:10"
    elif field == "type":
        other["activityTypeDTO"] = {"typeKey": "running"}
    elif field == "device":
        other["metadataDTO"] = {"deviceMetaDataDTO": {"deviceVersionPk": 2}}
    else:
        first["startTimeLocal"] = "2026-08-24T08:05:09+01:00"
        other["startTimeLocal"] = "2026-08-24T09:05:09+02:00"
    client, _ = _client_with_pages(monkeypatch, [[first, other], []])
    with pytest.raises(GarminPersonalApiError, match="Conflicting.*activity 123.*offset 0"):
        _discover_activities(client, CALENDAR_DATE)


def test_equivalent_duplicate_timestamps(monkeypatch: pytest.MonkeyPatch) -> None:
    first = _summary(123)
    other = _summary("00123")
    other["startTimeLocal"] = "2026-08-24T08:05:09.000"
    client, _ = _client_with_pages(monkeypatch, [[first, other, _summary(2)], []])
    assert [a.activity_id for a in _discover_activities(client, CALENDAR_DATE)] == ["123", "2"]


def test_details_are_shared_and_cached_across_overlapping_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = _summary(123)
    del first["activityTypeDTO"]
    client, session = _client_with_pages(
        monkeypatch, [[first], [first, _summary(2)], []]
    )
    calls: list[str] = []

    def details(activity_id: str) -> JsonValue:
        calls.append(activity_id)
        return {
            "activityTypeDTO": {"typeKey": "walking"},
            "metadataDTO": {"deviceMetaDataDTO": {"deviceVersionPk": "001021846"}},
        }

    monkeypatch.setattr(client, "get_activity", details)
    activities = _discover_activities(
        client, CALENDAR_DATE, device_names={"1021846": "FR970"}
    )
    assert calls == ["123", "2"]
    assert activities[0].filename == "FR970_08-05-09_walking_activity-123.zip"
    assert len(session.calls) == 3


@pytest.mark.parametrize(
    "details",
    [None, [], {}, {"metadataDTO": {"typekey": "walking"}},
     {"activityTypeDTO": {"typekey": "walking"}}, {"activityTypeDTO": None},
     {"activityTypeDTO": {"typeKey": "../walk"}}],
)
def test_invalid_or_missing_detail_type_is_an_error(
    details: JsonValue, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = _summary(123)
    del record["activityTypeDTO"]
    client, _ = _client_with_pages(monkeypatch, [[record]])
    monkeypatch.setattr(client, "get_activity", lambda activity_id: details)
    with pytest.raises(GarminPersonalApiError, match="activity 123"):
        _discover_activities(client, CALENDAR_DATE)


@pytest.mark.parametrize("failure", [requests.Timeout("detail timeout"),
                                   GarminPersonalApiError("detail HTTP error")])
def test_details_failure_is_not_device_fallback(
    failure: Exception, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = _client_with_pages(monkeypatch, [[_summary(123)]])

    def fail(activity_id: str) -> JsonValue:
        raise failure

    monkeypatch.setattr(client, "get_activity", fail)
    with pytest.raises(GarminPersonalApiError, match="metadata.*activity 123.*detail"):
        _discover_activities(client, CALENDAR_DATE, device_names={})


@pytest.mark.parametrize("device_key", [None, 0, False, [], {}, "unknown", 1.0, "999"])
def test_unmatched_device_values_use_literal_fallback(
    device_key: JsonValue, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = _summary(123)
    record["metadataDTO"] = {"deviceMetaDataDTO": {"deviceVersionPk": device_key}}
    client, session = _client_with_pages(monkeypatch, [[record], []])
    assert _discover_activities(client, CALENDAR_DATE, device_names={"1": "FR970"})[
        0
    ].filename == "device_08-05-09_walking_activity-123.zip"
    assert len(session.calls) == 2


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("key;name\n1022202;edge840\n1021846;FR970\n",
         {"1022202": "edge840", "1021846": "FR970"}),
        ('\ufeff"key","name"\n"001","FR970"\n', {"1": "FR970"}),
        (" name , key \n edge840 , 0002 \n\n", {"2": "edge840"}),
        ("key;name\n", {}),
    ],
)
def test_device_csv_supported_formats(
    content: str, expected: dict[str, str], tmp_path: Path
) -> None:
    path = tmp_path / "device.csv"
    path.write_text(content, encoding="utf-8")
    assert _load_device_csv(path) == expected


@pytest.mark.parametrize(
    "content",
    ["", "key|name\n1|FR970", "key;other\n1;x", "key;name;extra\n1;a;b",
     "key;name\n1;a\n01;b", "key;name\n0;a", "key;name\n-1;a", "key;name\n1.0;a",
     "key;name\n;FR970", "key;name\n1;", "key;name\n1", "key;name\n1;a;extra",
     "key;name\n1;../FR970", "key;name\n1;FR 970", 'key;name\n1;"unterminated',
     "key;name\n1;\u00e9", "key;key\n1;2", "key;name\n;"],
)
def test_invalid_device_csv_is_an_error(content: str, tmp_path: Path) -> None:
    path = tmp_path / "device.csv"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(GarminPersonalApiError, match="device CSV"):
        _load_device_csv(path)


def test_device_csv_read_failures_are_explicit(tmp_path: Path) -> None:
    path = tmp_path / "device.csv"
    with pytest.raises(GarminPersonalApiError, match="Cannot read device CSV"):
        _load_device_csv(path)
    path.write_bytes(b"key;name\n1;\xff")
    with pytest.raises(GarminPersonalApiError, match="Cannot read device CSV"):
        _load_device_csv(path)
