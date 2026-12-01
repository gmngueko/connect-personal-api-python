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
from garmin_personal_api.downloads import _discover_activity_ids

from .helpers import StubSession, make_response

CALENDAR_DATE = "2026-08-24"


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
        [{"activityId": n} for n in range(start, min(start + 20, count + 1))]
        for start in range(1, count + 1, 20)
    ]
    pages.append([])
    client, session = _client_with_pages(monkeypatch, pages)

    assert _discover_activity_ids(client, calendar_date) == [str(n) for n in range(1, count + 1)]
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
        monkeypatch, [wrap([{"activityId": 123}]), wrap([])]
    )
    assert _discover_activity_ids(client, CALENDAR_DATE) == ["123"]


def test_discovery_short_overlapping_pages_preserve_order_and_use_raw_offsets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, session = _client_with_pages(
        monkeypatch,
        [
            [{"activityId": "0003"}, {"activityId": 1}, {"activityId": "3"}],
            [{"activityId": "01"}, {"activityId": 2}],
            [{"activityId": "4"}],
            [],
        ],
    )
    assert _discover_activity_ids(client, CALENDAR_DATE) == ["3", "1", "2", "4"]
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
        _discover_activity_ids(client, CALENDAR_DATE)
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
        _discover_activity_ids(client, CALENDAR_DATE)


def test_discovery_rejects_missing_id_on_later_page(monkeypatch: pytest.MonkeyPatch) -> None:
    client, session = _client_with_pages(monkeypatch, [[{"activityId": 1}], [{}]])
    with pytest.raises(GarminPersonalApiError, match="activityId.*offset 1"):
        _discover_activity_ids(client, CALENDAR_DATE)
    assert len(session.calls) == 2


def test_discovery_rejects_nonprogressing_page(monkeypatch: pytest.MonkeyPatch) -> None:
    client, session = _client_with_pages(
        monkeypatch, [[{"activityId": 1}], [{"activityId": "01"}, {"activityId": 1}]]
    )
    with pytest.raises(GarminPersonalApiError, match="no progress.*offset 1"):
        _discover_activity_ids(client, CALENDAR_DATE)
    assert len(session.calls) == 2


@pytest.mark.parametrize("status", [401, 429, 500])
def test_discovery_preserves_http_errors(status: int) -> None:
    session = StubSession(make_response({"error": "failed"}, status_code=status))
    client = GarminPersonalApiClient("token", session=session)
    with pytest.raises(HttpError) as raised:
        _discover_activity_ids(client, CALENDAR_DATE)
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
        _discover_activity_ids(client, CALENDAR_DATE)
    assert raised.value is failure


def test_discovery_preserves_invalid_json_errors() -> None:
    client = GarminPersonalApiClient(
        "token", session=StubSession(make_response(None, raw_text="{invalid"))
    )
    with pytest.raises(requests.exceptions.JSONDecodeError):
        _discover_activity_ids(client, CALENDAR_DATE)
