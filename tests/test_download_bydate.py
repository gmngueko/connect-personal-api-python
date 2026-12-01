"""CLI integration tests for downloading all activity ZIPs on a date."""

import logging
from pathlib import Path
from typing import Any

import pytest
import requests

from garmin_personal_api import GarminPersonalApiClient, cli, downloads

from .helpers import StubSession, make_response
from .test_cli import _stub_authenticator

DAY = "2026-08-24"
ZIP = b"PK\x03\x04original\xff"


@pytest.fixture
def batch_session(monkeypatch: pytest.MonkeyPatch) -> StubSession:
    session = StubSession()
    client = GarminPersonalApiClient("token", session=session)
    monkeypatch.setattr(cli, "PersonalApiAuthenticator", _stub_authenticator([]))
    monkeypatch.setattr(cli, "GarminPersonalApiClient", lambda *args, **kwargs: client)

    def response(url: str) -> requests.Response:
        if "/search/" in url:
            offset = session.calls[-1][2]["params"]["start"]
            return make_response(
                [{"activityId": n} for n in range(offset + 1, min(offset + 21, 46))]
            )
        result = make_response(None)
        result._content = ZIP
        return result

    monkeypatch.setattr(session, "_response_for", response)
    return session


def _run(destination: Path, *options: str) -> int:
    return cli.main([
        "--api-key", "personal-key", "--quiet",
        "activity-download-bydate", "--date", DAY, "-o", str(destination), *options,
    ])


def test_batch_downloads_all_zips(
    batch_session: StubSession, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    destination = tmp_path / "nested" / "downloads"
    assert _run(destination) == 0
    files = sorted(destination.iterdir())
    assert {p.name for p in files} == {f"activity-{n}.zip" for n in range(1, 46)}
    assert all(p.read_bytes() == ZIP for p in files)
    calls = batch_session.calls
    assert [c[2]["params"]["start"] for c in calls[:4]] == [0, 20, 40, 45]
    assert all(c[2]["params"]["startDate"] == DAY == c[2]["params"]["endDate"] for c in calls[:4])
    assert all("/download-service/" in c[1] for c in calls[4:])
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.count("Saved ") == 45
    assert "Downloaded 45 ZIP files" in captured.err
    assert batch_session.closed


def test_batch_default_directory(
    batch_session: StubSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    assert cli.main(["--api-key", "personal-key", "activity-download-bydate", "--date", DAY]) == 0
    assert len(list(tmp_path.glob("activity-*.zip"))) == 45


def test_batch_preflights_every_collision_and_supports_force(
    batch_session: StubSession, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    existing = tmp_path / "activity-45.zip"
    existing.write_bytes(b"old")
    assert _run(tmp_path) == 1
    assert list(tmp_path.iterdir()) == [existing]
    assert existing.read_bytes() == b"old"
    assert len(batch_session.calls) == 4
    assert "Saved 0 ZIP files before failure" in capsys.readouterr().err
    assert _run(tmp_path, "--force") == 0
    assert existing.read_bytes() == ZIP


def test_batch_empty_does_not_create_directory(
    batch_session: StubSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(batch_session, "_response_for", lambda url: make_response([]))
    destination = tmp_path / "absent"
    assert _run(destination) == 0
    assert not destination.exists()
    assert len(batch_session.calls) == 1
    assert f"No activities found for {DAY}." in capsys.readouterr().err


@pytest.mark.parametrize("failure", ["http", "network", "write", "race"])
def test_batch_partial_failure_preserves_completed_files(
    failure: str, batch_session: StubSession, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    original_response = batch_session._response_for
    original_link = downloads.os.link

    def response(url: str) -> requests.Response:
        if url.endswith("/activity/2"):
            if failure == "http":
                return make_response({"error": "failed"}, status_code=500)
            if failure == "network":
                raise requests.Timeout("timed out")
            if failure == "race":
                (tmp_path / "activity-2.zip").write_bytes(b"racing writer")
        return original_response(url)

    def link(source: Any, destination: Any) -> None:
        if failure == "write" and Path(destination).name == "activity-2.zip":
            raise PermissionError("write denied")
        original_link(source, destination)

    monkeypatch.setattr(batch_session, "_response_for", response)
    monkeypatch.setattr(downloads.os, "link", link)
    assert _run(tmp_path) == 1
    assert (tmp_path / "activity-1.zip").read_bytes() == ZIP
    assert not (tmp_path / "activity-3.zip").exists()
    assert not list(tmp_path.glob(".*"))
    assert len(batch_session.calls) == 6
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "activity 2" in captured.err
    assert "Saved 1 ZIP files before failure" in captured.err
    assert "Downloaded" not in captured.err
    if failure == "race":
        assert (tmp_path / "activity-2.zip").read_bytes() == b"racing writer"
    else:
        assert not (tmp_path / "activity-2.zip").exists()


def test_batch_rejects_file_as_directory(
    batch_session: StubSession, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    destination = tmp_path / "file"
    destination.write_bytes(b"old")
    assert _run(destination) == 1
    assert destination.read_bytes() == b"old"
    assert "directory" in capsys.readouterr().err


def test_batch_malformed_later_page_does_not_write(
    batch_session: StubSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pages = iter([[{"activityId": 1}], [{}]])
    monkeypatch.setattr(batch_session, "_response_for", lambda url: make_response(next(pages)))
    assert _run(tmp_path / "absent") == 1
    assert list(tmp_path.iterdir()) == []
    assert len(batch_session.calls) == 2


def test_batch_directory_creation_failure(
    batch_session: StubSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail(*args: Any, **kwargs: Any) -> None:
        raise PermissionError("mkdir denied")

    monkeypatch.setattr(Path, "mkdir", fail)
    assert _run(tmp_path / "absent") == 1
    assert len(batch_session.calls) == 4
    assert "Saved 0 ZIP files before failure" in capsys.readouterr().err


def test_batch_quiet_preserves_progress_without_request_logs(
    batch_session: StubSession, tmp_path: Path, caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    caplog.set_level(logging.INFO)
    assert _run(tmp_path) == 0
    assert not [r for r in caplog.records if r.name.startswith("garmin_personal_api")]
    assert "Downloaded 45 ZIP files" in capsys.readouterr().err


def test_batch_authentication_failure(
    batch_session: StubSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise requests.ConnectionError("authentication unavailable")

    monkeypatch.setattr(cli, "PersonalApiAuthenticator", fail)
    assert _run(tmp_path / "absent") == 1
    assert batch_session.calls == []
    assert not (tmp_path / "absent").exists()
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "authentication unavailable" in captured.err
    assert "Saved 0 ZIP files before failure" in captured.err


@pytest.mark.parametrize("force", [False, True])
def test_batch_directory_collision_never_overwritten(
    force: bool, batch_session: StubSession, tmp_path: Path
) -> None:
    (tmp_path / "activity-45.zip").mkdir()
    assert _run(tmp_path, *(["--force"] if force else [])) == 1
    assert len(batch_session.calls) == 4
    assert (tmp_path / "activity-45.zip").is_dir()


def test_batch_dangling_symlink_preflight_without_symlink_privileges(
    batch_session: StubSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_lstat = Path.lstat

    def lstat(path: Path) -> Any:
        if path.name == "activity-45.zip":
            return object()
        return original_lstat(path)

    monkeypatch.setattr(Path, "lstat", lstat)
    assert _run(tmp_path) == 1
    assert len(batch_session.calls) == 4


def test_batch_malformed_first_response_is_failure_not_empty(
    batch_session: StubSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(batch_session, "_response_for", lambda url: make_response({}))
    assert _run(tmp_path / "absent") == 1
    assert not (tmp_path / "absent").exists()
    captured = capsys.readouterr()
    assert "No activities" not in captured.err
    assert "Saved 0 ZIP files before failure" in captured.err


def test_download_iterator_saves_only_as_consumed(
    batch_session: StubSession, tmp_path: Path
) -> None:
    client = GarminPersonalApiClient("token", session=batch_session)
    iterator = downloads._download_activity_files(client, ["1", "2"], tmp_path)
    assert batch_session.calls == []
    assert next(iterator) == (tmp_path / "activity-1.zip", len(ZIP))
    assert not (tmp_path / "activity-2.zip").exists()
    assert len(batch_session.calls) == 1
    iterator.close()


@pytest.mark.parametrize("envelope", [None, "activities", "activityList"])
def test_batch_short_overlapping_pages_download_each_unique_id_once(
    envelope: str | None, batch_session: StubSession, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pages = iter([
        [{"activityId": "001"}, {"activityId": 2}],
        [{"activityId": "02"}, {"activityId": 3}],
        [],
    ])
    original_response = batch_session._response_for

    def response(url: str) -> requests.Response:
        if "/search/" in url:
            page = next(pages)
            return make_response(page if envelope is None else {envelope: page})
        return original_response(url)

    monkeypatch.setattr(batch_session, "_response_for", response)
    assert _run(tmp_path) == 0
    assert {p.name for p in tmp_path.iterdir()} == {
        "activity-1.zip", "activity-2.zip", "activity-3.zip",
    }
    assert [call[2]["params"]["start"] for call in batch_session.calls[:3]] == [0, 2, 4]
    assert [call[1].rsplit("/", 1)[-1] for call in batch_session.calls[3:]] == ["1", "2", "3"]


def test_batch_repeated_page_fails_before_downloads(
    batch_session: StubSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        batch_session, "_response_for", lambda url: make_response([{"activityId": 1}])
    )
    assert _run(tmp_path / "absent") == 1
    assert len(batch_session.calls) == 2
    assert list(tmp_path.iterdir()) == []
    assert "no progress" in capsys.readouterr().err


def test_batch_exact_page_multiple_downloads_every_activity(
    batch_session: StubSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_response = batch_session._response_for

    def response(url: str) -> requests.Response:
        if "/search/" in url and batch_session.calls[-1][2]["params"]["start"] == 40:
            return make_response([])
        return original_response(url)

    monkeypatch.setattr(batch_session, "_response_for", response)
    assert _run(tmp_path) == 0
    assert len(list(tmp_path.iterdir())) == 40
    assert [call[2]["params"]["start"] for call in batch_session.calls[:3]] == [0, 20, 40]
    assert len(batch_session.calls) == 43


def test_batch_request_logs_enabled_without_quiet(
    batch_session: StubSession, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    assert cli.main([
        "--api-key", "personal-key", "activity-download-bydate",
        "--date", DAY, "-o", str(tmp_path),
    ]) == 0
    requests_logged = [
        r for r in caplog.records
        if r.name.startswith("garmin_personal_api") and r.getMessage().startswith("GET ")
    ]
    assert len(requests_logged) == len(batch_session.calls)
