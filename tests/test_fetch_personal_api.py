"""Offline tests for the Garmin Personal API fetcher and normaliser.

Canned raw responses mirror the verified endpoint payload shapes; HTTP is
replaced with an in-memory transport. No network, broker or real key.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pandas as pd
import pytest

from garmin import adapter as garmin_adapter
from garmin import fetch_personal_api as fetcher

BASE = datetime(2026, 12, 22, 23, 0, tzinfo=UTC)
FAKE_KEY = "fake-personal-api-key"
FAKE_TOKEN = "aGVhZGVy.eyJleHAiOjQxMDI0NDQ4MDB9.c2ln"
SENTINELS = (
    "SENTINEL_ACCOUNT",
    "SENTINEL_EMAIL@example.test",
    "SENTINEL_DEVICE_SERIAL",
    "SENTINEL_EMAIL",
    "SENTINEL_TOKEN",
    "SENTINEL_LOCAL",
)


def ms(minute: int, second: int = 0) -> int:
    return int((BASE + timedelta(minutes=minute, seconds=second)).timestamp() * 1000)


def iso(minute: int, second: int = 0) -> str:
    return (
        (BASE + timedelta(minutes=minute, seconds=second)).isoformat().replace("+00:00", "Z")
    )


def _identifiers() -> dict[str, Any]:
    return {
        "userProfilePK": 99112233,
        "userProfilePk": 99112233,
        "id": 44556677,
        "deviceId": SENTINELS[2],
        "uuid": "SENTINEL_ACCOUNT",
        "emailAddress": SENTINELS[1],
        "fullName": SENTINELS[0],
        "accessToken": SENTINELS[4],
    }


def make_raw(
    *,
    spo2_mode: str = "single",
    hrv_mode: str = "readings",
    include_motion: bool = False,
    include_stages: bool = False,
) -> dict[str, Any]:
    sleep: dict[str, Any] = {
        "calendarDate": "2026-12-23",
        "sleepStartTimestampGMT": ms(0),
        "sleepEndTimestampGMT": ms(10),
        "sleepTimeSeconds": 600,
        "averageSpO2Value": 96.0,
        "averageRespirationValue": 13.0,
        "avgHeartRate": 62.0,
        **_identifiers(),
        "sleepNeed": {"deviceId": SENTINELS[2], "userProfilePk": 99112233},
    }

    spo2: dict[str, Any] = {**_identifiers(), "calendarDate": "2026-12-23"}
    if spo2_mode == "single":
        spo2["spO2SingleValues"] = [
            [ms(0), 95, True],
            [ms(4), 96, True],
            [ms(8), 97, True],
            [ms(12), 70, True],
        ]
        spo2["spO2HourlyAverages"] = [[ms(0), 90, None]]
        spo2["averageSpO2"] = 95.5
    elif spo2_mode == "hourly":
        spo2["spO2SingleValues"] = None
        spo2["spO2HourlyAverages"] = [[ms(0), 94, None], [ms(5), 95, None], [ms(20), 99, None]]
    elif spo2_mode == "summary":
        spo2["spO2SingleValues"] = None
        spo2["spO2HourlyAverages"] = None
        spo2["averageSpO2"] = 95.5
    elif spo2_mode == "absent":
        sleep.pop("averageSpO2Value")
        spo2["spO2SingleValues"] = None
        spo2["spO2HourlyAverages"] = None
    else:
        raise ValueError(spo2_mode)

    heart_rate = {
        **_identifiers(),
        "calendarDate": "2026-12-23",
        "heartRateValues": [
            [ms(0), 60],
            [ms(2), 61],
            [ms(4), 62],
            [ms(6), 63],
            [ms(8), 64],
            [ms(12), 150],
            [ms(1), None],
        ],
    }

    hrv: dict[str, Any] = {
        **{k: v for k, v in _identifiers().items() if k == "userProfilePk"},
        "hrvSummary": {"lastNightAvg": 46.0, "lastNight5MinHigh": 73.0, "weeklyAvg": None},
    }
    if hrv_mode == "readings":
        hrv["hrvReadings"] = [
            {
                "hrvValue": 40,
                "readingTimeGMT": iso(0),
                "readingTimeLocal": SENTINELS[5],
            },
            {"hrvValue": 42, "readingTimeGMT": iso(4)},
            {"hrvValue": 44, "readingTimeGMT": iso(8)},
            {"hrvValue": 99, "readingTimeGMT": iso(15)},
        ]
    elif hrv_mode == "nightly-summary":
        hrv["hrvReadings"] = []
    elif hrv_mode == "absent":
        hrv["hrvReadings"] = []
        hrv.pop("hrvSummary")
    else:
        raise ValueError(hrv_mode)

    if include_motion:
        sleep["sleepMovement"] = [
            {"startGMT": iso(1), "activityLevel": 0.2},
            {"startGMT": iso(5), "activityLevel": 0.4},
            {"startGMT": iso(12), "activityLevel": 0.9},
            {"startGMT": iso(2)},
        ]
    if include_stages:
        sleep["sleepLevels"] = [
            {"startGMT": iso(0), "endGMT": iso(2), "activityLevel": 0},
            {"startGMT": iso(2), "endGMT": iso(4), "activityLevel": 1},
            {"startGMT": iso(4), "endGMT": iso(6), "activityLevel": 2},
            {"startGMT": iso(6), "endGMT": iso(7), "activityLevel": 3},
            {"startGMT": iso(7), "endGMT": iso(8), "activityLevel": 9},
        ]

    daily_summaries = {
        "data": [
            {
                "calendarDate": "2026-12-23",
                "movement": {"steps": {"value": 100}},
                "respiration": {"avgValue": 15},
                "uuid": "SENTINEL_ACCOUNT",
            }
        ]
    }
    return {
        "sleep": sleep,
        "heart_rate": heart_rate,
        "spo2": spo2,
        "hrv": hrv,
        "daily_summaries": daily_summaries,
    }


class FakeTransport:
    def __init__(self, responses: dict[str, tuple[int, bytes]] | None = None):
        self.responses = responses or {}
        self.calls: list[tuple[str, str, dict[str, str], float]] = []

    def __call__(
        self, method: str, url: str, headers: dict[str, str], timeout: float
    ) -> tuple[int, bytes]:
        self.calls.append((method, url, headers, timeout))
        for needle, response in self.responses.items():
            if needle in url:
                return response
        raise AssertionError(f"unexpected URL {url}")


def data_responses(raw: dict[str, Any], token: str = FAKE_TOKEN) -> dict[str, tuple[int, bytes]]:
    return {
        fetcher.TOKEN_PATH: (200, token.encode()),
        "/sleep-service/sleep/dailySleep": (200, json.dumps(raw["sleep"]).encode()),
        "/wellness-service/wellness/dailyHeartRate": (200, json.dumps(raw["heart_rate"]).encode()),
        "/wellness-service/wellness/daily/spo2acclimation": (200, json.dumps(raw["spo2"]).encode()),
        "/hrv-service/hrv/": (200, json.dumps(raw["hrv"]).encode()),
        "/usersummary-service/v2/dailysummaries": (
            200,
            json.dumps(raw["daily_summaries"]).encode(),
        ),
    }


# ── Normaliser ───────────────────────────────────────────────


def test_normalise_single_spo2_hr_and_hrv_readings():
    raw = make_raw()
    fixture = fetcher.normalise_night(raw, "2026-12-23")
    assert fixture["night"] == "2026-12-23"
    assert fixture["source"]["device"] == "Garmin Venu 3"
    assert fixture["source"]["method"] == "personal-api"
    assert fixture["source"]["sleepStart"] == "2026-12-22T23:00:00Z"
    assert fixture["source"]["sleepEnd"] == "2026-12-22T23:10:00Z"
    assert fixture["source"]["spo2Source"] == "samples"
    assert fixture["source"]["hrvSource"] == "readings"
    assert fixture["source"]["motionSource"] == "absent"
    assert fixture["channels"]["spo2"] == [
        {"t": "2026-12-22T23:00:00Z", "v": 95.0},
        {"t": "2026-12-22T23:04:00Z", "v": 96.0},
        {"t": "2026-12-22T23:08:00Z", "v": 97.0},
    ]
    assert fixture["channels"]["hr"] == [
        {"t": iso(0), "v": 60.0},
        {"t": iso(2), "v": 61.0},
        {"t": iso(4), "v": 62.0},
        {"t": iso(6), "v": 63.0},
        {"t": iso(8), "v": 64.0},
    ]
    assert fixture["channels"]["hrv"] == [
        {"t": iso(0), "v": 40.0},
        {"t": iso(4), "v": 42.0},
        {"t": iso(8), "v": 44.0},
    ]
    assert fixture["channels"]["motion"] == []
    assert fixture["channels"]["stages"] == []
    result = garmin_adapter.adapt_fixture(fixture)
    assert [row["minute"] for row in result.rows] == list(range(9))


def test_normalise_hourly_averages_when_single_values_absent():
    fixture = fetcher.normalise_night(make_raw(spo2_mode="hourly"), "2026-12-23")
    assert fixture["source"]["spo2Source"] == "samples"
    assert fixture["channels"]["spo2"] == [
        {"t": iso(0), "v": 94.0},
        {"t": iso(5), "v": 95.0},
    ]


def test_summary_only_spo2_is_flagged_and_adapter_refuses():
    fixture = fetcher.normalise_night(make_raw(spo2_mode="summary"), "2026-12-23")
    assert fixture["source"]["spo2Source"] == "summary"
    assert fixture["channels"]["spo2"] == []
    with pytest.raises(garmin_adapter.SummaryOnlySpO2Error):
        garmin_adapter.adapt_fixture(fixture)


def test_absent_spo2_is_flagged_and_adapter_refuses():
    fixture = fetcher.normalise_night(make_raw(spo2_mode="absent"), "2026-12-23")
    assert fixture["source"]["spo2Source"] == "absent"
    with pytest.raises(garmin_adapter.MissingVitalError):
        garmin_adapter.adapt_fixture(fixture)


def test_hrv_nightly_summary_flagged_and_held_across_window():
    fixture = fetcher.normalise_night(make_raw(hrv_mode="nightly-summary"), "2026-12-23")
    assert fixture["source"]["hrvSource"] == "nightly-summary"
    assert fixture["channels"]["hrv"] == [{"t": iso(0), "v": 46.0}]
    result = garmin_adapter.adapt_fixture(fixture)
    assert result.hrv_source == "nightly-summary"
    assert all(row["hrv"] == 46.0 for row in result.rows)


def test_hrv_readings_preferred_over_nightly_summary():
    fixture = fetcher.normalise_night(make_raw(hrv_mode="readings"), "2026-12-23")
    assert fixture["source"]["hrvSource"] == "readings"
    assert len(fixture["channels"]["hrv"]) == 3


def test_hrv_absent_flagged_and_adapter_fallback_works():
    fixture = fetcher.normalise_night(make_raw(hrv_mode="absent"), "2026-12-23")
    assert fixture["source"]["hrvSource"] == "absent"
    assert fixture["channels"]["hrv"] == []
    with pytest.raises(garmin_adapter.MissingVitalError):
        garmin_adapter.adapt_fixture(fixture)
    result = garmin_adapter.adapt_fixture(fixture, allow_fallback=True)
    assert result.hrv_source == "fallback-35"
    assert all(row["hrv"] == 35.0 for row in result.rows)


def test_fixture_excludes_account_identifiers_and_tokens():
    fixture = fetcher.normalise_night(make_raw(), "2026-12-23")
    rendered = json.dumps(fixture)
    for sentinel in SENTINELS:
        assert sentinel not in rendered
    forbidden_keys = {
        "userProfilePK",
        "userProfilePk",
        "id",
        "deviceId",
        "uuid",
        "emailAddress",
        "fullName",
        "accessToken",
        "readingTimeLocal",
    }

    def walk(value: Any) -> list[str]:
        if isinstance(value, dict):
            return list(value.keys()) + [k for v in value.values() for k in walk(v)]
        if isinstance(value, list):
            return [k for v in value for k in walk(v)]
        return []

    assert not forbidden_keys.intersection(walk(fixture))


def test_motion_epochs_and_stage_intervals_parsed_when_present():
    fixture = fetcher.normalise_night(
        make_raw(include_motion=True, include_stages=True), "2026-12-23"
    )
    assert fixture["source"]["motionSource"] == "epochs"
    assert fixture["channels"]["motion"] == [
        {"t": iso(1), "v": 0.2},
        {"t": iso(5), "v": 0.4},
    ]
    assert fixture["channels"]["stages"] == [
        {"start": iso(0), "end": iso(2), "stage": "deep"},
        {"start": iso(2), "end": iso(4), "stage": "light"},
        {"start": iso(4), "end": iso(6), "stage": "rem"},
        {"start": iso(6), "end": iso(7), "stage": "awake"},
    ]


def test_bad_sleep_payload_raises_named_fetch_error():
    with pytest.raises(fetcher.FetchError, match="no sleep data"):
        fetcher.normalise_night({"sleep": {}}, "2026-12-23")
    raw = make_raw()
    raw["sleep"]["sleepEndTimestampGMT"] = raw["sleep"]["sleepStartTimestampGMT"]
    with pytest.raises(fetcher.FetchError, match="invalid sleep window"):
        fetcher.normalise_night(raw, "2026-12-23")


def test_fixture_and_csv_serialisation_are_deterministic(tmp_path):
    raw = make_raw()
    first = fetcher.normalise_night(raw, "2026-12-23")
    second = fetcher.normalise_night(raw, "2026-12-23")
    path_a = fetcher.write_fixture(first, tmp_path / "a")
    path_b = fetcher.write_fixture(second, tmp_path / "b")
    assert path_a.read_bytes() == path_b.read_bytes()
    result = garmin_adapter.adapt_fixture(first)
    csv_a = garmin_adapter.render_csv(result.rows)
    csv_b = garmin_adapter.render_csv(garmin_adapter.adapt_fixture(second).rows)
    assert csv_a == csv_b


# ── Auth / HTTP ──────────────────────────────────────────────


def test_exchange_api_key_uses_apikey_header_and_returns_token():
    transport = FakeTransport({fetcher.TOKEN_PATH: (200, FAKE_TOKEN.encode())})
    token = fetcher.exchange_api_key(FAKE_KEY, transport=transport)
    assert token == FAKE_TOKEN
    method, url, headers, _timeout = transport.calls[0]
    assert method == "POST"
    assert url == f"{fetcher.DEFAULT_BASE_URL}{fetcher.TOKEN_PATH}"
    assert headers["Authorization"] == f"ApiKey {FAKE_KEY}"


def test_fetch_raw_uses_bearer_token_and_query_params():
    raw = make_raw()
    transport = FakeTransport(data_responses(raw))
    result = fetcher.fetch_raw("2026-12-23", FAKE_TOKEN, transport=transport)
    assert set(result) == {"sleep", "heart_rate", "spo2", "hrv", "daily_summaries"}
    get_calls = [call for call in transport.calls if call[0] == "GET"]
    assert len(get_calls) == 5
    for _method, url, headers, _timeout in get_calls:
        assert headers["Authorization"] == f"Bearer {FAKE_TOKEN}"
    assert any("/dailySleep?date=2026-12-23" in call[1] for call in get_calls)
    assert any("/dailyHeartRate?date=2026-12-23" in call[1] for call in get_calls)
    assert any("/spo2acclimation/2026-12-23" in call[1] for call in get_calls)
    assert any("/hrv-service/hrv/2026-12-23" in call[1] for call in get_calls)
    assert any(
        "/dailysummaries?startDate=2026-12-23&endDate=2026-12-23" in call[1]
        for call in get_calls
    )


@pytest.mark.parametrize("status", [401, 403, 429, 500, 503])
def test_token_http_errors_are_named_and_do_not_leak_secret(status):
    transport = FakeTransport({fetcher.TOKEN_PATH: (status, b'{"error":"no"}')})
    with pytest.raises(fetcher.FetchError) as excinfo:
        fetcher.exchange_api_key(FAKE_KEY, transport=transport)
    message = str(excinfo.value)
    assert "token exchange failed" in message
    assert f"HTTP {status}" in message
    assert FAKE_KEY not in message
    assert FAKE_TOKEN not in message


def test_data_http_error_names_endpoint_status_and_not_token():
    responses = data_responses(make_raw())
    responses["/hrv-service/hrv/"] = (429, b"rate limited")
    transport = FakeTransport(responses)
    with pytest.raises(fetcher.FetchError) as excinfo:
        fetcher.fetch_raw("2026-12-23", FAKE_TOKEN, transport=transport)
    message = str(excinfo.value)
    assert "hrv request failed with HTTP 429" in message
    assert "rate limited" in message
    assert FAKE_TOKEN not in message


def test_non_jwt_token_and_non_json_data_raise_fetch_error():
    transport = FakeTransport({fetcher.TOKEN_PATH: (200, b"plain-token")})
    with pytest.raises(fetcher.FetchError, match="non-JWT"):
        fetcher.exchange_api_key(FAKE_KEY, transport=transport)

    responses = data_responses(make_raw())
    responses["/sleep-service/sleep/dailySleep"] = (200, b"not json")
    transport = FakeTransport(responses)
    with pytest.raises(fetcher.FetchError, match="sleep response was not valid JSON"):
        fetcher.fetch_raw("2026-12-23", FAKE_TOKEN, transport=transport)


def test_api_key_loading_from_env_or_file_and_missing(tmp_path, monkeypatch):
    monkeypatch.delenv("GARMIN_API_KEY", raising=False)
    env_file = tmp_path / ".env.development"
    env_file.write_text(f"OTHER=1\nGARMIN_API_KEY={FAKE_KEY}\n", encoding="utf-8")
    assert fetcher.load_api_key(env_file) == FAKE_KEY

    monkeypatch.setenv("GARMIN_API_KEY", "env-key")
    assert fetcher.load_api_key(tmp_path / "missing") == "env-key"

    monkeypatch.delenv("GARMIN_API_KEY", raising=False)
    with pytest.raises(fetcher.FetchError, match="GARMIN_API_KEY is not set"):
        fetcher.load_api_key(tmp_path / "missing")
    with pytest.raises(fetcher.FetchError, match="GARMIN_API_KEY is not set"):
        fetcher.load_api_key(tmp_path / "empty.env")


# ── CLI wiring (mocked HTTP) ─────────────────────────────────


def test_cli_fetches_normalises_saves_raw_and_writes_csv(tmp_path, monkeypatch, capsys):
    raw = make_raw()
    transport = FakeTransport(data_responses(raw))
    monkeypatch.setenv("GARMIN_API_KEY", FAKE_KEY)
    monkeypatch.setattr(fetcher, "_urllib_transport", transport)
    out_dir = tmp_path / "out"
    raw_dir = tmp_path / "raw"

    code = fetcher.main(
        ["--date", "2026-12-23", "--out-dir", str(out_dir), "--raw-dir", str(raw_dir)]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "spo2Source=samples" in captured.out
    assert "hrvSource: readings" in captured.out
    assert FAKE_KEY not in captured.out + captured.err
    assert FAKE_TOKEN not in captured.out + captured.err

    fixture_path = out_dir / "2026-12-23.json"
    csv_path = out_dir / "2026-12-23.csv"
    assert fixture_path.is_file()
    assert csv_path.is_file()
    fixture_text = fixture_path.read_text(encoding="utf-8")
    for sentinel in SENTINELS:
        assert sentinel not in fixture_text
    df = pd.read_csv(csv_path)
    assert list(df.columns) == ["minute", "spo2", "hr", "hrv", "motion", "event"]
    assert set(df["event"]) == {"unlabeled"}
    assert sorted(p.name for p in (raw_dir / "2026-12-23").iterdir()) == [
        "daily_summaries.json",
        "heart_rate.json",
        "hrv.json",
        "sleep.json",
        "spo2.json",
    ]


def test_cli_summary_only_spo2_writes_fixture_then_exits_nonzero(
    tmp_path, monkeypatch, capsys
):
    raw = make_raw(spo2_mode="summary")
    transport = FakeTransport(data_responses(raw))
    monkeypatch.setenv("GARMIN_API_KEY", FAKE_KEY)
    monkeypatch.setattr(fetcher, "_urllib_transport", transport)
    out_dir = tmp_path / "out"
    code = fetcher.main(
        ["--date", "2026-12-23", "--out-dir", str(out_dir), "--raw-dir", str(tmp_path / "raw")]
    )
    captured = capsys.readouterr()
    assert code == 2
    assert "SummaryOnlySpO2Error" in captured.err
    assert FAKE_KEY not in captured.err
    assert (out_dir / "2026-12-23.json").is_file()
    assert not (out_dir / "2026-12-23.csv").exists()


def test_cli_hrv_absent_refuses_unless_allow_fallback(tmp_path, monkeypatch, capsys):
    raw = make_raw(hrv_mode="absent")
    transport = FakeTransport(data_responses(raw))
    monkeypatch.setenv("GARMIN_API_KEY", FAKE_KEY)
    monkeypatch.setattr(fetcher, "_urllib_transport", transport)
    out_dir = tmp_path / "out"
    args = ["--date", "2026-12-23", "--out-dir", str(out_dir), "--raw-dir", str(tmp_path / "raw")]
    assert fetcher.main(args) == 2
    assert "MissingVitalError" in capsys.readouterr().err
    assert not (out_dir / "2026-12-23.csv").exists()

    assert fetcher.main([*args, "--allow-fallback"]) == 0
    captured = capsys.readouterr()
    assert "hrvSource: fallback-35" in captured.out
    df = pd.read_csv(out_dir / "2026-12-23.csv")
    assert (df["hrv"] == 35.0).all()


def test_cli_http_failure_exits_nonzero_without_leaking_key(tmp_path, monkeypatch, capsys):
    transport = FakeTransport({fetcher.TOKEN_PATH: (401, b"unauthorized")})
    monkeypatch.setenv("GARMIN_API_KEY", FAKE_KEY)
    monkeypatch.setattr(fetcher, "_urllib_transport", transport)
    out_dir = tmp_path / "out"
    code = fetcher.main(
        ["--date", "2026-12-23", "--out-dir", str(out_dir), "--raw-dir", str(tmp_path / "raw")]
    )
    captured = capsys.readouterr()
    assert code == 2
    assert "FetchError: token exchange failed with HTTP 401" in captured.err
    assert FAKE_KEY not in captured.out + captured.err
    assert not (out_dir / "2026-12-23.json").exists()
    assert not (out_dir / "2026-12-23.csv").exists()


def test_cli_invalid_date_exits_nonzero(capsys):
    code = fetcher.main(["--date", "2026-13-40"])
    captured = capsys.readouterr()
    assert code == 2
    assert "FetchError: --date must be YYYY-MM-DD" in captured.err
