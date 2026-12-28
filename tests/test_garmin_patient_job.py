"""Offline tests for the nightly per-patient Garmin job.

Transport, garmin_keys/devices store and publisher subprocess are stubbed:
no network, no Postgres, no broker and no real key.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import types
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography.fernet import Fernet

from garmin import fetch_personal_api as fetcher
from garmin import patient_job

PATIENT_ID = "11111111-2222-4333-8444-555555555555"
OTHER_PATIENT_ID = "99999999-8888-4777-8666-555555555555"
THIRD_PATIENT_ID = "22222222-3333-4444-8555-666666666666"
NIGHT = "2026-12-23"
FAKE_KEY = "sentinel-personal-api-key-123"
FAKE_TOKEN = "aGVhZGVy.eyJleHAiOjQxMDI0NDQ4MDB9.c2ln"
SENTINEL_EMAIL = "sentinel-email@example.test"
BASE = datetime(2026, 12, 22, 23, 0, tzinfo=UTC)

RAW_FILES = ["daily_summaries.json", "heart_rate.json", "hrv.json", "sleep.json", "spo2.json"]


def ms(minute: int) -> int:
    return int((BASE + timedelta(minutes=minute)).timestamp() * 1000)


def iso(minute: int) -> str:
    return (BASE + timedelta(minutes=minute)).isoformat().replace("+00:00", "Z")


def make_raw(*, spo2_mode: str = "single", hrv_mode: str = "readings") -> dict[str, Any]:
    sleep: dict[str, Any] = {
        "calendarDate": NIGHT,
        "sleepStartTimestampGMT": ms(0),
        "sleepEndTimestampGMT": ms(10),
        "averageSpO2Value": 96.0,
        "emailAddress": SENTINEL_EMAIL,
    }
    spo2: dict[str, Any] = {"calendarDate": NIGHT}
    if spo2_mode == "summary":
        spo2["spO2SingleValues"] = None
        spo2["spO2HourlyAverages"] = None
        spo2["averageSpO2"] = 95.5
    else:
        spo2["spO2SingleValues"] = [
            [ms(0), 95, True],
            [ms(4), 96, True],
            [ms(8), 97, True],
            [ms(12), 70, True],
        ]
        spo2["spO2HourlyAverages"] = [[ms(0), 90, None]]
    heart_rate = {
        "calendarDate": NIGHT,
        "heartRateValues": [[ms(0), 60], [ms(2), 61], [ms(4), 62], [ms(6), 63], [ms(8), 64]],
    }
    hrv: dict[str, Any] = {}
    if hrv_mode == "readings":
        hrv["hrvReadings"] = [
            {"hrvValue": 40, "readingTimeGMT": iso(0)},
            {"hrvValue": 42, "readingTimeGMT": iso(4)},
            {"hrvValue": 44, "readingTimeGMT": iso(8)},
        ]
    return {
        "sleep": sleep,
        "heart_rate": heart_rate,
        "spo2": spo2,
        "hrv": hrv,
        "daily_summaries": {"data": [{"calendarDate": NIGHT}]},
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


def data_responses(raw: dict[str, Any]) -> dict[str, tuple[int, bytes]]:
    return {
        fetcher.TOKEN_PATH: (200, FAKE_TOKEN.encode()),
        "/sleep-service/sleep/dailySleep": (200, json.dumps(raw["sleep"]).encode()),
        "/wellness-service/wellness/dailyHeartRate": (200, json.dumps(raw["heart_rate"]).encode()),
        "/wellness-service/wellness/daily/spo2acclimation": (
            200,
            json.dumps(raw["spo2"]).encode(),
        ),
        "/hrv-service/hrv/": (200, json.dumps(raw["hrv"]).encode()),
        "/usersummary-service/v2/dailysummaries": (
            200,
            json.dumps(raw["daily_summaries"]).encode(),
        ),
    }


class FirstTokenUnauthorizedTransport:
    def __init__(self, inner: FakeTransport):
        self.inner = inner
        self.token_calls = 0

    def __call__(
        self, method: str, url: str, headers: dict[str, str], timeout: float
    ) -> tuple[int, bytes]:
        if fetcher.TOKEN_PATH in url:
            self.token_calls += 1
            if self.token_calls == 1:
                return 401, b"unauthorized"
        return self.inner(method, url, headers, timeout)


class FakeStore:
    """In-memory KeyStore double; records every call for assertions."""

    def __init__(
        self,
        records: list[patient_job.KeyRecord],
        *,
        device_conflicts: set[str] | None = None,
        row_status: dict[str, tuple[str, str | None]] | None = None,
        fetch_nights: dict[str, str | None] | None = None,
    ):
        self.records = {record.patient_id: record for record in records}
        self.active = list(records)
        self.device_conflicts = device_conflicts or set()
        self.device_binds: list[tuple[str, str]] = []
        self.outcomes: list[dict[str, Any]] = []
        self.due_dates: list[str] = []
        # patient_id -> (status, last_fetch_status); unset rows are active.
        defaults = {record.patient_id: ("active", None) for record in records}
        self.row_status = defaults | (row_status or {})
        self.fetch_nights = {
            record.patient_id: None for record in records
        } | (fetch_nights or {})

    def list_active_keys(self) -> list[patient_job.KeyRecord]:
        return [
            record
            for record in self.active
            if self.row_status[record.patient_id][0] == "active"
        ]

    def list_due_keys(self, calendar_date: str) -> list[patient_job.KeyRecord]:
        self.due_dates.append(calendar_date)
        return [
            record
            for record in self.active
            if self.row_status[record.patient_id][0] == "active"
            and not (
                self.fetch_nights.get(record.patient_id) == calendar_date
                and self.row_status[record.patient_id][1] == "ok"
            )
        ]

    def list_queued_keys(self) -> list[patient_job.KeyRecord]:
        return [
            record
            for record in self.active
            if self.row_status[record.patient_id] == ("active", "queued")
        ]

    def get_key(self, patient_id: str) -> patient_job.KeyRecord | None:
        return self.records.get(patient_id)

    def bind_garmin_device(self, patient_id: str, device_id: str) -> bool:
        self.device_binds.append((patient_id, device_id))
        return device_id not in self.device_conflicts

    def record_fetch(
        self, patient_id: str, night: str, status: str, *, invalidate_key: bool
    ) -> None:
        self.outcomes.append(
            {
                "patient_id": patient_id,
                "night": night,
                "status": status,
                "invalidate_key": invalidate_key,
            }
        )
        current, _ = self.row_status[patient_id]
        self.row_status[patient_id] = (
            "invalid" if invalidate_key else current,
            status,
        )
        self.fetch_nights[patient_id] = night


def new_enc_key() -> str:
    return Fernet.generate_key().decode("utf-8")


def make_record(
    patient_id: str = PATIENT_ID,
    *,
    api_key: str = FAKE_KEY,
    enc_key: str,
    ciphertext: bytes | None = None,
) -> patient_job.KeyRecord:
    encrypted = (
        ciphertext
        if ciphertext is not None
        else Fernet(enc_key.encode("utf-8")).encrypt(api_key.encode("utf-8"))
    )
    return patient_job.KeyRecord(patient_id=patient_id, api_key_enc=encrypted)


def run_one(
    tmp_path: Path,
    record: patient_job.KeyRecord,
    enc_key: str,
    transport: FakeTransport,
    *,
    store: FakeStore | None = None,
    publish=None,
    dry_run: bool = False,
) -> tuple[str, FakeStore, list[tuple[Path, str]]]:
    store = store or FakeStore([record])
    publish_calls: list[tuple[Path, str]] = []

    def fake_publish(csv_path: Path, patient_id: str) -> bool:
        publish_calls.append((csv_path, patient_id))
        return True if publish is None else publish(csv_path, patient_id)

    status = patient_job.run_patient(
        record,
        night=NIGHT,
        store=store,
        enc_key=enc_key,
        raw_root=tmp_path / "raw",
        patients_root=tmp_path / "patients",
        transport=transport,
        publish=fake_publish,
        dry_run=dry_run,
    )
    return status, store, publish_calls


# ── Success path ─────────────────────────────────────────────


def test_ok_writes_per_patient_paths_binds_full_uuid_device_and_publishes(tmp_path):
    enc_key = new_enc_key()
    record = make_record(enc_key=enc_key)
    transport = FakeTransport(data_responses(make_raw()))

    status, store, publish_calls = run_one(tmp_path, record, enc_key, transport)

    assert status == "ok"
    patient_dir = tmp_path / "patients" / PATIENT_ID
    fixture_path = patient_dir / f"{NIGHT}.json"
    csv_path = patient_dir / f"{NIGHT}.csv"
    assert fixture_path.is_file()
    assert csv_path.is_file()
    fixture_text = fixture_path.read_text(encoding="utf-8")
    assert SENTINEL_EMAIL not in fixture_text
    csv_lines = csv_path.read_text(encoding="utf-8").splitlines()
    assert csv_lines[0] == "minute,spo2,hr,hrv,motion,event"
    assert len(csv_lines) > 1
    assert all(line.endswith(",unlabeled") for line in csv_lines[1:])

    raw_dir = tmp_path / "raw" / PATIENT_ID / NIGHT
    assert sorted(path.name for path in raw_dir.iterdir()) == RAW_FILES

    expected_device = f"garmin-{PATIENT_ID}"
    assert store.device_binds == [(PATIENT_ID, expected_device)]
    assert store.device_binds[0][1] == patient_job.device_id_for(PATIENT_ID)
    assert publish_calls == [(csv_path, PATIENT_ID)]
    assert store.outcomes == [
        {
            "patient_id": PATIENT_ID,
            "night": NIGHT,
            "status": "ok",
            "invalidate_key": False,
        }
    ]


def test_dry_run_writes_files_but_skips_device_publish_and_status(tmp_path):
    enc_key = new_enc_key()
    record = make_record(enc_key=enc_key)
    transport = FakeTransport(data_responses(make_raw()))

    status, store, publish_calls = run_one(
        tmp_path, record, enc_key, transport, dry_run=True
    )

    assert status == "ok"
    assert (tmp_path / "patients" / PATIENT_ID / f"{NIGHT}.json").is_file()
    assert (tmp_path / "patients" / PATIENT_ID / f"{NIGHT}.csv").is_file()
    assert store.device_binds == []
    assert publish_calls == []
    assert store.outcomes == []


# ── Fetch failure mapping ────────────────────────────────────


@pytest.mark.parametrize(
    ("needle", "http_status"),
    [
        (fetcher.TOKEN_PATH, 401),
        (fetcher.TOKEN_PATH, 403),
        ("/hrv-service/hrv/", 401),
        ("/sleep-service/sleep/dailySleep", 403),
    ],
)
def test_auth_failed_http_401_403_marks_key_invalid(
    tmp_path, needle, http_status
):
    enc_key = new_enc_key()
    record = make_record(enc_key=enc_key)
    responses = data_responses(make_raw())
    responses[needle] = (http_status, b"denied")
    transport = FakeTransport(responses)

    status, store, publish_calls = run_one(tmp_path, record, enc_key, transport)

    assert status == "auth_failed"
    assert store.outcomes == [
        {
            "patient_id": PATIENT_ID,
            "night": NIGHT,
            "status": "auth_failed",
            "invalidate_key": True,
        }
    ]
    assert publish_calls == []
    assert store.device_binds == []
    assert not (tmp_path / "patients" / PATIENT_ID / f"{NIGHT}.json").exists()


@pytest.mark.parametrize(
    ("needle", "http_status"),
    [
        (fetcher.TOKEN_PATH, 429),
        ("/usersummary-service/v2/dailysummaries", 429),
    ],
)
def test_rate_limited_429_stays_active(tmp_path, needle, http_status):
    enc_key = new_enc_key()
    record = make_record(enc_key=enc_key)
    responses = data_responses(make_raw())
    responses[needle] = (http_status, b"slow down")
    transport = FakeTransport(responses)

    status, store, publish_calls = run_one(tmp_path, record, enc_key, transport)

    assert status == "rate_limited"
    assert store.outcomes[0]["status"] == "rate_limited"
    assert store.outcomes[0]["invalidate_key"] is False
    assert publish_calls == []


def test_no_sleep_data_is_no_data_and_stays_active(tmp_path):
    enc_key = new_enc_key()
    record = make_record(enc_key=enc_key)
    raw = make_raw()
    raw["sleep"] = {}
    transport = FakeTransport(data_responses(raw))

    status, store, publish_calls = run_one(tmp_path, record, enc_key, transport)

    assert status == "no_data"
    assert store.outcomes[0]["status"] == "no_data"
    assert store.outcomes[0]["invalidate_key"] is False
    assert publish_calls == []
    assert not (tmp_path / "patients" / PATIENT_ID / f"{NIGHT}.json").exists()
    raw_dir = tmp_path / "raw" / PATIENT_ID / NIGHT
    assert sorted(path.name for path in raw_dir.iterdir()) == RAW_FILES


def test_other_fetch_failure_maps_to_bounded_no_data(tmp_path):
    enc_key = new_enc_key()
    record = make_record(enc_key=enc_key)
    responses = data_responses(make_raw())
    responses[fetcher.TOKEN_PATH] = (500, b"server error")
    transport = FakeTransport(responses)

    status, store, publish_calls = run_one(tmp_path, record, enc_key, transport)

    assert status == "no_data"
    assert store.outcomes[0]["invalidate_key"] is False
    assert publish_calls == []


def test_fetch_error_classification_table():
    assert patient_job.classify_fetch_error(fetcher.FetchError("token failed with HTTP 401")) == "auth_failed"
    assert patient_job.classify_fetch_error(fetcher.FetchError("hrv failed with HTTP 403")) == "auth_failed"
    assert patient_job.classify_fetch_error(fetcher.FetchError("spo2 failed with HTTP 429")) == "rate_limited"
    assert (
        patient_job.classify_fetch_error(
            fetcher.FetchError(f"no sleep data returned for {NIGHT}")
        )
        == "no_data"
    )
    assert (
        patient_job.classify_fetch_error(
            fetcher.FetchError("could not reach Garmin Personal API: timeout")
        )
        == "no_data"
    )


# ── Adapter refusals ─────────────────────────────────────────


@pytest.mark.parametrize(
    ("spo2_mode", "hrv_mode", "expected"),
    [
        ("summary", "readings", "adapter_refused:SummaryOnlySpO2Error"),
        ("single", "absent", "adapter_refused:MissingVitalError"),
    ],
)
def test_adapter_refusal_records_class_writes_fixture_and_skips_publish(
    tmp_path, spo2_mode, hrv_mode, expected
):
    enc_key = new_enc_key()
    record = make_record(enc_key=enc_key)
    transport = FakeTransport(data_responses(make_raw(spo2_mode=spo2_mode, hrv_mode=hrv_mode)))

    status, store, publish_calls = run_one(tmp_path, record, enc_key, transport)

    assert status == expected
    assert store.outcomes == [
        {
            "patient_id": PATIENT_ID,
            "night": NIGHT,
            "status": expected,
            "invalidate_key": False,
        }
    ]
    assert publish_calls == []
    assert store.device_binds == []
    patient_dir = tmp_path / "patients" / PATIENT_ID
    assert (patient_dir / f"{NIGHT}.json").is_file()
    assert not (patient_dir / f"{NIGHT}.csv").exists()


# ── Device registry + publish failures ───────────────────────


def test_device_bound_to_another_patient_is_publish_failed(tmp_path):
    enc_key = new_enc_key()
    record = make_record(enc_key=enc_key)
    device_id = f"garmin-{PATIENT_ID}"
    store = FakeStore([record], device_conflicts={device_id})
    transport = FakeTransport(data_responses(make_raw()))

    status, store, publish_calls = run_one(
        tmp_path, record, enc_key, transport, store=store
    )

    assert status == "publish_failed"
    assert store.device_binds == [(PATIENT_ID, device_id)]
    assert publish_calls == []
    assert store.outcomes == [
        {
            "patient_id": PATIENT_ID,
            "night": NIGHT,
            "status": "publish_failed",
            "invalidate_key": False,
        }
    ]
    assert (tmp_path / "patients" / PATIENT_ID / f"{NIGHT}.csv").is_file()


def test_publisher_nonzero_exit_is_publish_failed(tmp_path):
    enc_key = new_enc_key()
    record = make_record(enc_key=enc_key)
    transport = FakeTransport(data_responses(make_raw()))

    status, store, publish_calls = run_one(
        tmp_path, record, enc_key, transport, publish=lambda _csv, _pid: False
    )

    assert status == "publish_failed"
    assert len(publish_calls) == 1
    assert store.outcomes[0]["status"] == "publish_failed"
    assert store.outcomes[0]["invalidate_key"] is False


# ── Per-patient isolation ────────────────────────────────────


def test_per_patient_auth_failure_does_not_abort_loop(tmp_path):
    enc_key = new_enc_key()
    first = make_record(PATIENT_ID, enc_key=enc_key)
    second = make_record(OTHER_PATIENT_ID, enc_key=enc_key)
    store = FakeStore([first, second])
    transport = FirstTokenUnauthorizedTransport(FakeTransport(data_responses(make_raw())))
    publish_calls: list[tuple[Path, str]] = []

    def fake_publish(csv_path: Path, patient_id: str) -> bool:
        publish_calls.append((csv_path, patient_id))
        return True

    outcomes = patient_job.run_job(
        [first, second],
        night=NIGHT,
        store=store,
        enc_key=enc_key,
        raw_root=tmp_path / "raw",
        patients_root=tmp_path / "patients",
        transport=transport,
        publish=fake_publish,
    )

    assert outcomes == [(PATIENT_ID, "auth_failed"), (OTHER_PATIENT_ID, "ok")]
    assert [outcome["status"] for outcome in store.outcomes] == ["auth_failed", "ok"]
    assert [outcome["invalidate_key"] for outcome in store.outcomes] == [True, False]
    assert publish_calls == [
        (tmp_path / "patients" / OTHER_PATIENT_ID / f"{NIGHT}.csv", OTHER_PATIENT_ID)
    ]
    assert not (tmp_path / "patients" / PATIENT_ID / f"{NIGHT}.json").exists()
    assert (tmp_path / "patients" / OTHER_PATIENT_ID / f"{NIGHT}.json").is_file()


def test_decrypt_failure_is_isolated_and_keeps_key_active(tmp_path, caplog):
    enc_key = new_enc_key()
    broken = make_record(PATIENT_ID, enc_key=enc_key, ciphertext=b"not-a-fernet-token")
    working = make_record(OTHER_PATIENT_ID, enc_key=enc_key)
    store = FakeStore([broken, working])
    transport = FakeTransport(data_responses(make_raw()))
    publish_calls: list[tuple[Path, str]] = []

    def fake_publish(csv_path: Path, patient_id: str) -> bool:
        publish_calls.append((csv_path, patient_id))
        return True

    outcomes = patient_job.run_job(
        [broken, working],
        night=NIGHT,
        store=store,
        enc_key=enc_key,
        raw_root=tmp_path / "raw",
        patients_root=tmp_path / "patients",
        transport=transport,
        publish=fake_publish,
    )

    assert outcomes == [(PATIENT_ID, "publish_failed"), (OTHER_PATIENT_ID, "ok")]
    assert store.outcomes[0]["status"] == "publish_failed"
    assert store.outcomes[0]["invalidate_key"] is False
    assert publish_calls == [
        (tmp_path / "patients" / OTHER_PATIENT_ID / f"{NIGHT}.csv", OTHER_PATIENT_ID)
    ]
    assert enc_key not in caplog.text
    assert "not-a-fernet-token" not in caplog.text


def test_status_write_failure_does_not_abort_loop(tmp_path):
    class FlakyStore(FakeStore):
        def __init__(self, records):
            super().__init__(records)
            self.record_failures = 1

        def record_fetch(self, patient_id, night, status, *, invalidate_key):
            if self.record_failures:
                self.record_failures -= 1
                raise RuntimeError("db write failed")
            super().record_fetch(patient_id, night, status, invalidate_key=invalidate_key)

    enc_key = new_enc_key()
    first = make_record(PATIENT_ID, enc_key=enc_key)
    second = make_record(OTHER_PATIENT_ID, enc_key=enc_key)
    store = FlakyStore([first, second])
    transport = FakeTransport(data_responses(make_raw()))

    outcomes = patient_job.run_job(
        [first, second],
        night=NIGHT,
        store=store,
        enc_key=enc_key,
        raw_root=tmp_path / "raw",
        patients_root=tmp_path / "patients",
        transport=transport,
        publish=lambda _csv, _pid: True,
    )

    assert outcomes == [(PATIENT_ID, "ok"), (OTHER_PATIENT_ID, "ok")]
    assert [outcome["patient_id"] for outcome in store.outcomes] == [OTHER_PATIENT_ID]


# ── Publisher subprocess invocation ──────────────────────────


def test_run_publisher_uses_patient_env_and_strips_legacy_creds(tmp_path, monkeypatch):
    captured: dict[str, Any] = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured.update(kwargs)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(patient_job.subprocess, "run", fake_run)
    monkeypatch.setenv("MQTT_HOST", "broker.test")
    monkeypatch.setenv("MQTT_PORT", "1883")
    monkeypatch.setenv("MQTT_AUTH_SECRET", "secret-value")
    monkeypatch.setenv("MQTT_USER", "legacy-user")
    monkeypatch.setenv("MQTT_PASSWORD", "legacy-password")
    monkeypatch.delenv("GARMIN_PUBLISH_INTERVAL", raising=False)
    csv_path = tmp_path / f"{NIGHT}.csv"

    assert patient_job.run_publisher(csv_path, PATIENT_ID) is True

    assert captured["cmd"] == [sys.executable, str(patient_job.PUBLISHER_SCRIPT)]
    assert captured["cwd"] == str(patient_job.REPO_ROOT)
    assert captured["check"] is False
    env = captured["env"]
    assert env["PATIENT_ID"] == PATIENT_ID
    assert env["DEVICE_ID"] == f"garmin-{PATIENT_ID}"
    assert env["CSV_PATH"] == str(csv_path)
    assert env["LOOP_CSV"] == "false"
    assert env["PUBLISH_INTERVAL"] == "0.05"
    assert env["MQTT_HOST"] == "broker.test"
    assert env["MQTT_PORT"] == "1883"
    assert env["MQTT_AUTH_SECRET"] == "secret-value"
    assert "MQTT_USER" not in env
    assert "MQTT_PASSWORD" not in env


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "127.0.0.1"),
        ("", "127.0.0.1"),
        ("   ", "127.0.0.1"),
        ("broker", "127.0.0.1"),
        ("BROKER", "127.0.0.1"),
        (" mosquitto ", "127.0.0.1"),
        ("127.0.0.1", "127.0.0.1"),
        ("10.0.0.5", "10.0.0.5"),
        ("example.com", "example.com"),
        (" 10.0.0.5 ", "10.0.0.5"),
    ],
)
def test_host_mqtt_host_maps_compose_names_and_preserves_explicit(value, expected):
    assert patient_job.host_mqtt_host(value) == expected


def test_run_publisher_rewrites_compose_broker_to_loopback(tmp_path, monkeypatch):
    captured: dict[str, Any] = {}

    def fake_run(cmd, **kwargs):
        captured.update(kwargs)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(patient_job.subprocess, "run", fake_run)
    monkeypatch.setenv("MQTT_HOST", "broker")
    monkeypatch.setenv("MQTT_PORT", "1883")

    assert patient_job.run_publisher(tmp_path / "n.csv", PATIENT_ID) is True

    env = captured["env"]
    assert env["MQTT_HOST"] == "127.0.0.1"
    assert env["MQTT_PORT"] == "1883"


def test_run_publisher_rewrites_mosquitto_and_empty_mqtt_host(tmp_path, monkeypatch):
    captured: dict[str, Any] = {}

    def fake_run(cmd, **kwargs):
        captured.update(kwargs)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(patient_job.subprocess, "run", fake_run)
    for raw in (" Mosquitto ", ""):
        monkeypatch.setenv("MQTT_HOST", raw)
        captured.clear()
        assert patient_job.run_publisher(tmp_path / "n.csv", PATIENT_ID) is True
        assert captured["env"]["MQTT_HOST"] == "127.0.0.1"


def test_run_publisher_preserves_explicit_custom_mqtt_host(tmp_path, monkeypatch):
    captured: dict[str, Any] = {}

    def fake_run(cmd, **kwargs):
        captured.update(kwargs)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(patient_job.subprocess, "run", fake_run)
    monkeypatch.setenv("MQTT_HOST", "mqtt.example.com")

    assert patient_job.run_publisher(tmp_path / "n.csv", PATIENT_ID) is True
    assert captured["env"]["MQTT_HOST"] == "mqtt.example.com"


def test_run_publisher_interval_env_override(tmp_path, monkeypatch):
    captured: dict[str, Any] = {}

    def fake_run(cmd, **kwargs):
        captured.update(kwargs)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(patient_job.subprocess, "run", fake_run)
    monkeypatch.setenv("GARMIN_PUBLISH_INTERVAL", "0.2")
    assert patient_job.run_publisher(tmp_path / "n.csv", PATIENT_ID) is True
    assert captured["env"]["PUBLISH_INTERVAL"] == "0.2"


def test_run_publisher_nonzero_and_timeout_return_false(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(
        patient_job.subprocess,
        "run",
        lambda cmd, **_kwargs: subprocess.CompletedProcess(cmd, 3),
    )
    assert patient_job.run_publisher(tmp_path / "n.csv", PATIENT_ID) is False

    def raise_timeout(cmd, **_kwargs):
        raise subprocess.TimeoutExpired(cmd, patient_job.PUBLISH_TIMEOUT)

    monkeypatch.setattr(patient_job.subprocess, "run", raise_timeout)
    assert patient_job.run_publisher(tmp_path / "n.csv", PATIENT_ID) is False
    assert "exited with code 3" in caplog.text
    assert "TimeoutExpired" in caplog.text


# ── Secrets never logged ─────────────────────────────────────


def test_no_secrets_logged_on_success_or_auth_failure(tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger="garmin.patient_job")
    enc_key = new_enc_key()
    record = make_record(enc_key=enc_key)
    transport = FakeTransport(data_responses(make_raw()))

    status, _, _ = run_one(tmp_path, record, enc_key, transport)
    assert status == "ok"
    assert FAKE_KEY not in caplog.text
    assert FAKE_TOKEN not in caplog.text
    assert enc_key not in caplog.text

    caplog.clear()
    responses = data_responses(make_raw())
    responses[fetcher.TOKEN_PATH] = (401, b"unauthorized")
    status, _, _ = run_one(tmp_path, record, enc_key, FakeTransport(responses))
    assert status == "auth_failed"
    assert FAKE_KEY not in caplog.text
    assert FAKE_TOKEN not in caplog.text
    assert enc_key not in caplog.text
    assert "auth_failed" in caplog.text


# ── Key decryption + env loading ─────────────────────────────


def test_decrypt_api_key_roundtrip_and_failures():
    enc_key = new_enc_key()
    ciphertext = Fernet(enc_key.encode("utf-8")).encrypt(FAKE_KEY.encode("utf-8"))
    assert patient_job.decrypt_api_key(ciphertext, enc_key) == FAKE_KEY

    with pytest.raises(patient_job.KeyConfigError, match="GARMIN_KEY_ENC_KEY"):
        patient_job.decrypt_api_key(ciphertext, "")
    with pytest.raises(patient_job.KeyConfigError, match="could not be decrypted") as excinfo:
        patient_job.decrypt_api_key(b"garbage", enc_key)
    assert enc_key not in str(excinfo.value)
    empty = Fernet(enc_key.encode("utf-8")).encrypt(b"   ")
    with pytest.raises(patient_job.KeyConfigError, match="empty"):
        patient_job.decrypt_api_key(empty, enc_key)


def test_load_env_file_does_not_override_existing_env(tmp_path, monkeypatch):
    env_file = tmp_path / ".env.development"
    env_file.write_text(
        "# comment\n"
        "DATABASE_URL=\"postgresql://user:pw@localhost:5432/db\"\n"
        "MQTT_HOST='broker'\n"
        "not a valid line\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("MQTT_HOST", raising=False)
    patient_job.load_env_file(env_file)
    assert patient_job.os.environ["DATABASE_URL"] == "postgresql://user:pw@localhost:5432/db"
    assert patient_job.os.environ["MQTT_HOST"] == "broker"

    monkeypatch.setenv("MQTT_HOST", "existing")
    patient_job.load_env_file(env_file)
    assert patient_job.os.environ["MQTT_HOST"] == "existing"
    patient_job.load_env_file(tmp_path / "missing.env")


# ── Host DSN rewrite ─────────────────────────────────────────


@pytest.mark.parametrize(
    ("dsn", "expected"),
    [
        (
            "postgresql://u:p@postgres:5432/db",
            "postgresql://u:p@127.0.0.1:5432/db",
        ),
        ("postgres://u:p@postgres/db", "postgres://u:p@127.0.0.1/db"),
        (
            "postgresql://sleep_user:p%40ss%3Aword%2F%3F%23@postgres:5432/sleep_monitor",
            "postgresql://sleep_user:p%40ss%3Aword%2F%3F%23@127.0.0.1:5432/sleep_monitor",
        ),
        (
            "postgresql://u:p@postgres:5432/db?sslmode=require&connect_timeout=5",
            "postgresql://u:p@127.0.0.1:5432/db?sslmode=require&connect_timeout=5",
        ),
        (
            "postgresql://postgres:postgres@postgres:5432/postgres",
            "postgresql://postgres:postgres@127.0.0.1:5432/postgres",
        ),
        (
            "postgresql://u:p@POSTGRES:5432/db",
            "postgresql://u:p@127.0.0.1:5432/db",
        ),
    ],
)
def test_host_database_url_rewrites_compose_host(dsn, expected):
    assert patient_job.host_database_url(dsn) == expected


@pytest.mark.parametrize(
    "dsn",
    [
        "postgresql://user:pass@mydb.abc123.eu-west-1.rds.amazonaws.com:5432/sleep_monitor?sslmode=require",
        "postgresql://sleep_user:pw@localhost:5432/sleep_monitor",
        "postgresql://sleep_user:pw@127.0.0.1:5432/sleep_monitor",
        "postgresql://sleep_user:pw@postgres.internal:5432/sleep_monitor",
        "postgresql://sleep_user:pw@postgres-staging:5432/sleep_monitor",
        "postgresql://u:p@[::1/db",
        "",
        "   ",
        "not-a-url",
    ],
)
def test_host_database_url_leaves_non_compose_hosts_unchanged(dsn):
    assert patient_job.host_database_url(dsn) == dsn


def test_cli_main_rewrites_compose_postgres_dsn_for_postgres_store(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(patient_job, "DEFAULT_ENV_FILE", tmp_path / "missing.env")
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql://sleep_user:p%40ss@postgres:5432/sleep_monitor"
    )
    monkeypatch.delenv("GARMIN_JOB_DATABASE_URL", raising=False)
    captured: dict[str, str] = {}

    class CapturingStore(FakeStore):
        def __init__(self, dsn: str):
            super().__init__([])
            captured["dsn"] = dsn

    monkeypatch.setattr(patient_job, "PostgresKeyStore", CapturingStore)
    code = patient_job.main(
        ["--queued", "--date", NIGHT],
        enc_key=new_enc_key(),
        raw_root=tmp_path / "raw",
        patients_root=tmp_path / "patients",
    )

    assert code == 0
    assert captured["dsn"] == "postgresql://sleep_user:p%40ss@127.0.0.1:5432/sleep_monitor"
    assert "no queued garmin_keys rows" in capsys.readouterr().out


def test_cli_main_garmin_job_database_url_overrides_database_url(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(patient_job, "DEFAULT_ENV_FILE", tmp_path / "missing.env")
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql://ignored:pw@postgres:5432/ignored"
    )
    monkeypatch.setenv(
        "GARMIN_JOB_DATABASE_URL",
        "postgresql://override:pw@db.example.rds.amazonaws.com:5432/sleep_monitor",
    )
    captured: dict[str, str] = {}

    class CapturingStore(FakeStore):
        def __init__(self, dsn: str):
            super().__init__([])
            captured["dsn"] = dsn

    monkeypatch.setattr(patient_job, "PostgresKeyStore", CapturingStore)
    code = patient_job.main(
        ["--all", "--date", NIGHT],
        enc_key=new_enc_key(),
        raw_root=tmp_path / "raw",
        patients_root=tmp_path / "patients",
    )

    assert code == 0
    assert (
        captured["dsn"]
        == "postgresql://override:pw@db.example.rds.amazonaws.com:5432/sleep_monitor"
    )


# ── CLI ──────────────────────────────────────────────────────


def test_cli_help_documents_options(capsys):
    with pytest.raises(SystemExit) as excinfo:
        patient_job.main(["--help"])
    assert excinfo.value.code == 0
    out = capsys.readouterr().out
    for flag in ("--all", "--queued", "--patient-id", "--date", "--dry-run"):
        assert flag in out


def test_cli_parser_requires_exclusive_selection():
    parser = patient_job.build_parser()
    args = parser.parse_args(["--all", "--date", NIGHT])
    assert args.all is True
    assert args.queued is False
    assert args.patient_id is None
    assert args.date == NIGHT
    args = parser.parse_args(["--patient-id", PATIENT_ID, "--date", NIGHT])
    assert args.patient_id == PATIENT_ID
    assert args.all is False
    assert args.queued is False
    args = parser.parse_args(["--queued", "--date", NIGHT])
    assert args.queued is True
    assert args.all is False
    assert args.patient_id is None
    assert args.date == NIGHT

    for bad in (
        [],
        ["--all", "--patient-id", PATIENT_ID],
        ["--queued", "--all"],
        ["--queued", "--patient-id", PATIENT_ID],
        ["--date", NIGHT],
    ):
        with pytest.raises(SystemExit) as excinfo:
            parser.parse_args(bad)
        assert excinfo.value.code == 2


def test_cli_main_validates_date_and_uuid(capsys):
    assert patient_job.main(["--all", "--date", "not-a-date"]) == 2
    assert "--date must be YYYY-MM-DD" in capsys.readouterr().err
    assert patient_job.main(["--patient-id", "not-a-uuid", "--date", NIGHT]) == 2
    assert "--patient-id must be a UUID" in capsys.readouterr().err


def test_cli_main_missing_enc_key_reports_error(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(patient_job, "DEFAULT_ENV_FILE", tmp_path / "missing.env")
    monkeypatch.delenv("GARMIN_KEY_ENC_KEY", raising=False)
    store = FakeStore([])
    code = patient_job.main(
        ["--all", "--date", NIGHT],
        store=store,
        enc_key=None,
        raw_root=tmp_path / "raw",
        patients_root=tmp_path / "patients",
    )
    assert code == 2
    assert "GARMIN_KEY_ENC_KEY is not set" in capsys.readouterr().err


def test_cli_main_runs_selected_patient_and_prints_summary(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(patient_job, "DEFAULT_ENV_FILE", tmp_path / "missing.env")
    enc_key = new_enc_key()
    record = make_record(enc_key=enc_key)
    store = FakeStore([record])
    transport = FakeTransport(data_responses(make_raw()))
    publish_calls: list[tuple[Path, str]] = []

    def fake_publish(csv_path: Path, patient_id: str) -> bool:
        publish_calls.append((csv_path, patient_id))
        return True

    code = patient_job.main(
        ["--patient-id", PATIENT_ID.upper(), "--date", NIGHT],
        store=store,
        transport=transport,
        publish=fake_publish,
        enc_key=enc_key,
        raw_root=tmp_path / "raw",
        patients_root=tmp_path / "patients",
    )

    captured = capsys.readouterr()
    assert code == 0
    assert f"{PATIENT_ID} {NIGHT} ok" in captured.out
    assert FAKE_KEY not in captured.out + captured.err
    assert FAKE_TOKEN not in captured.out + captured.err
    assert store.outcomes[0]["patient_id"] == PATIENT_ID
    assert publish_calls == [
        (tmp_path / "patients" / PATIENT_ID / f"{NIGHT}.csv", PATIENT_ID)
    ]


def test_cli_main_dry_run_skips_side_effects(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(patient_job, "DEFAULT_ENV_FILE", tmp_path / "missing.env")
    enc_key = new_enc_key()
    record = make_record(enc_key=enc_key)
    store = FakeStore([record])
    transport = FakeTransport(data_responses(make_raw()))

    def fail_publish(_csv: Path, _patient_id: str) -> bool:
        raise AssertionError("publisher must not run in dry-run")

    code = patient_job.main(
        ["--all", "--date", NIGHT, "--dry-run"],
        store=store,
        transport=transport,
        publish=fail_publish,
        enc_key=enc_key,
        raw_root=tmp_path / "raw",
        patients_root=tmp_path / "patients",
    )

    captured = capsys.readouterr()
    assert code == 0
    assert f"{PATIENT_ID} {NIGHT} ok" in captured.out
    assert store.device_binds == []
    assert store.outcomes == []
    assert (tmp_path / "patients" / PATIENT_ID / f"{NIGHT}.csv").is_file()


# ── --all due selection (idempotent nightly cron retries) ───


def test_list_due_keys_includes_retryable_rows_and_excludes_ok_for_date():
    enc_key = new_enc_key()
    ids = [f"{n:08d}-0000-4000-8000-000000000000" for n in range(1, 9)]
    records = [make_record(pid, enc_key=enc_key) for pid in ids]
    store = FakeStore(
        records,
        row_status={
            ids[0]: ("active", None),
            ids[1]: ("active", "ok"),
            ids[2]: ("active", "no_data"),
            ids[3]: ("active", "publish_failed"),
            ids[4]: ("active", "rate_limited"),
            ids[5]: ("active", "queued"),
            ids[6]: ("active", "ok"),
            ids[7]: ("invalid", "ok"),
        },
        fetch_nights={
            ids[1]: "2026-12-22",
            ids[2]: NIGHT,
            ids[3]: NIGHT,
            ids[4]: NIGHT,
            ids[5]: NIGHT,
            ids[6]: NIGHT,
            ids[7]: NIGHT,
        },
    )

    due = store.list_due_keys(NIGHT)

    assert [record.patient_id for record in due] == ids[:6]
    assert store.due_dates == [NIGHT]


def test_postgres_store_list_due_keys_query_filters_active_and_not_ok_for_date(
    monkeypatch,
):
    executed: list[tuple[str, object]] = []

    class FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def execute(self, sql, params=None):
            executed.append((sql, params))

        def fetchall(self):
            return [(PATIENT_ID, memoryview(b"cipher"))]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def cursor(self):
            return FakeCursor()

    fake_psycopg2 = types.SimpleNamespace(connect=lambda _dsn: FakeConnection())
    monkeypatch.setitem(sys.modules, "psycopg2", fake_psycopg2)
    store = patient_job.PostgresKeyStore("postgresql://unused")

    assert store.list_due_keys(NIGHT) == [
        patient_job.KeyRecord(patient_id=PATIENT_ID, api_key_enc=b"cipher")
    ]
    sql, params = executed[-1]
    normalised = " ".join(sql.split())
    assert "status = 'active'" in normalised
    assert "last_fetch_night IS DISTINCT FROM %s::date" in normalised
    assert "last_fetch_status IS DISTINCT FROM 'ok'" in normalised
    assert "ORDER BY patient_id" in normalised
    assert params == (NIGHT,)


def test_cli_main_all_processes_due_rows_and_skips_ok_night(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(patient_job, "DEFAULT_ENV_FILE", tmp_path / "missing.env")
    enc_key = new_enc_key()
    already_ok = make_record(PATIENT_ID, enc_key=enc_key)
    due_other_night = make_record(OTHER_PATIENT_ID, enc_key=enc_key)
    store = FakeStore(
        [already_ok, due_other_night],
        row_status={
            PATIENT_ID: ("active", "ok"),
            OTHER_PATIENT_ID: ("active", "ok"),
        },
        fetch_nights={PATIENT_ID: NIGHT, OTHER_PATIENT_ID: "2026-12-22"},
    )
    transport = FakeTransport(data_responses(make_raw()))

    code = patient_job.main(
        ["--all", "--date", NIGHT],
        store=store,
        transport=transport,
        publish=lambda _csv, _pid: True,
        enc_key=enc_key,
        raw_root=tmp_path / "raw",
        patients_root=tmp_path / "patients",
    )

    assert code == 0
    assert capsys.readouterr().out.splitlines() == [f"{OTHER_PATIENT_ID} {NIGHT} ok"]
    assert store.due_dates == [NIGHT]
    assert [outcome["patient_id"] for outcome in store.outcomes] == [OTHER_PATIENT_ID]
    assert store.row_status[PATIENT_ID] == ("active", "ok")
    assert store.fetch_nights[PATIENT_ID] == NIGHT


def test_cli_main_all_with_no_active_keys_prints_summary_and_exits_zero(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(patient_job, "DEFAULT_ENV_FILE", tmp_path / "missing.env")
    store = FakeStore([])

    code = patient_job.main(
        ["--all", "--date", NIGHT],
        store=store,
        enc_key=new_enc_key(),
        raw_root=tmp_path / "raw",
        patients_root=tmp_path / "patients",
    )

    assert code == 0
    captured = capsys.readouterr()
    assert f"no due garmin_keys rows for {NIGHT}" in captured.out
    assert store.due_dates == [NIGHT]


def test_cli_main_all_when_every_row_ok_for_date_is_noop(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(patient_job, "DEFAULT_ENV_FILE", tmp_path / "missing.env")
    enc_key = new_enc_key()
    record = make_record(enc_key=enc_key)
    store = FakeStore(
        [record],
        row_status={PATIENT_ID: ("active", "ok")},
        fetch_nights={PATIENT_ID: NIGHT},
    )

    class FailOnFetchTransport:
        def __call__(self, *_args, **_kwargs):
            raise AssertionError("already-ok night must not re-fetch")

    code = patient_job.main(
        ["--all", "--date", NIGHT],
        store=store,
        transport=FailOnFetchTransport(),
        publish=lambda _csv, _pid: True,
        enc_key=enc_key,
        raw_root=tmp_path / "raw",
        patients_root=tmp_path / "patients",
    )

    assert code == 0
    assert f"no due garmin_keys rows for {NIGHT}" in capsys.readouterr().out
    assert store.due_dates == [NIGHT]
    assert store.outcomes == []


# ── --queued selection and status consumption ────────────────


def test_postgres_store_list_queued_keys_query_filters_active_and_queued(
    monkeypatch,
):
    executed: list[str] = []

    class FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def execute(self, sql, params=None):
            executed.append(sql)

        def fetchall(self):
            return [(PATIENT_ID, memoryview(b"cipher"))]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def cursor(self):
            return FakeCursor()

    fake_psycopg2 = types.SimpleNamespace(connect=lambda _dsn: FakeConnection())
    monkeypatch.setitem(sys.modules, "psycopg2", fake_psycopg2)
    store = patient_job.PostgresKeyStore("postgresql://unused")

    assert store.list_queued_keys() == [
        patient_job.KeyRecord(patient_id=PATIENT_ID, api_key_enc=b"cipher")
    ]
    queued_sql = " ".join(executed[-1].split())
    assert "status = 'active'" in queued_sql
    assert "last_fetch_status = 'queued'" in queued_sql
    assert "ORDER BY patient_id" in queued_sql

    assert store.list_active_keys() == [
        patient_job.KeyRecord(patient_id=PATIENT_ID, api_key_enc=b"cipher")
    ]
    active_sql = " ".join(executed[-1].split())
    assert "status = 'active'" in active_sql
    assert "last_fetch_status" not in active_sql


def test_cli_main_queued_selects_only_active_queued_rows(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(patient_job, "DEFAULT_ENV_FILE", tmp_path / "missing.env")
    enc_key = new_enc_key()
    queued = make_record(PATIENT_ID, enc_key=enc_key)
    already_fetched = make_record(OTHER_PATIENT_ID, enc_key=enc_key)
    invalid_queued = make_record(THIRD_PATIENT_ID, enc_key=enc_key)
    store = FakeStore(
        [queued, already_fetched, invalid_queued],
        row_status={
            PATIENT_ID: ("active", "queued"),
            OTHER_PATIENT_ID: ("active", "ok"),
            THIRD_PATIENT_ID: ("invalid", "queued"),
        },
    )
    transport = FakeTransport(data_responses(make_raw()))

    code = patient_job.main(
        ["--queued", "--date", NIGHT],
        store=store,
        transport=transport,
        publish=lambda _csv, _pid: True,
        enc_key=enc_key,
        raw_root=tmp_path / "raw",
        patients_root=tmp_path / "patients",
    )

    captured = capsys.readouterr()
    assert code == 0
    assert captured.out.splitlines() == [f"{PATIENT_ID} {NIGHT} ok"]
    assert store.outcomes == [
        {
            "patient_id": PATIENT_ID,
            "night": NIGHT,
            "status": "ok",
            "invalidate_key": False,
        }
    ]
    assert store.row_status[PATIENT_ID] == ("active", "ok")
    assert store.row_status[OTHER_PATIENT_ID] == ("active", "ok")
    assert store.row_status[THIRD_PATIENT_ID] == ("invalid", "queued")


def test_cli_main_all_still_includes_queued_rows(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(patient_job, "DEFAULT_ENV_FILE", tmp_path / "missing.env")
    enc_key = new_enc_key()
    record = make_record(enc_key=enc_key)
    store = FakeStore([record], row_status={PATIENT_ID: ("active", "queued")})
    transport = FakeTransport(data_responses(make_raw()))

    code = patient_job.main(
        ["--all", "--date", NIGHT],
        store=store,
        transport=transport,
        publish=lambda _csv, _pid: True,
        enc_key=enc_key,
        raw_root=tmp_path / "raw",
        patients_root=tmp_path / "patients",
    )

    assert code == 0
    assert f"{PATIENT_ID} {NIGHT} ok" in capsys.readouterr().out
    assert store.row_status[PATIENT_ID] == ("active", "ok")


def test_cli_main_queued_no_data_consumes_queue_and_stays_active(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(patient_job, "DEFAULT_ENV_FILE", tmp_path / "missing.env")
    enc_key = new_enc_key()
    record = make_record(enc_key=enc_key)
    store = FakeStore([record], row_status={PATIENT_ID: ("active", "queued")})
    raw = make_raw()
    raw["sleep"] = {}
    transport = FakeTransport(data_responses(raw))

    code = patient_job.main(
        ["--queued", "--date", NIGHT],
        store=store,
        transport=transport,
        publish=lambda _csv, _pid: True,
        enc_key=enc_key,
        raw_root=tmp_path / "raw",
        patients_root=tmp_path / "patients",
    )

    assert code == 0
    assert f"{PATIENT_ID} {NIGHT} no_data" in capsys.readouterr().out
    assert store.row_status[PATIENT_ID] == ("active", "no_data")
    assert store.outcomes[0]["invalidate_key"] is False
    assert store.list_queued_keys() == []


def test_cli_main_queued_auth_failed_flips_key_invalid(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(patient_job, "DEFAULT_ENV_FILE", tmp_path / "missing.env")
    enc_key = new_enc_key()
    record = make_record(enc_key=enc_key)
    store = FakeStore([record], row_status={PATIENT_ID: ("active", "queued")})
    responses = data_responses(make_raw())
    responses[fetcher.TOKEN_PATH] = (401, b"unauthorized")
    transport = FakeTransport(responses)

    code = patient_job.main(
        ["--queued", "--date", NIGHT],
        store=store,
        transport=transport,
        publish=lambda _csv, _pid: True,
        enc_key=enc_key,
        raw_root=tmp_path / "raw",
        patients_root=tmp_path / "patients",
    )

    assert code == 0
    assert f"{PATIENT_ID} {NIGHT} auth_failed" in capsys.readouterr().out
    assert store.row_status[PATIENT_ID] == ("invalid", "auth_failed")
    assert store.outcomes[0]["invalidate_key"] is True


def test_cli_main_queued_dry_run_leaves_status_unchanged(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(patient_job, "DEFAULT_ENV_FILE", tmp_path / "missing.env")
    enc_key = new_enc_key()
    record = make_record(enc_key=enc_key)
    store = FakeStore([record], row_status={PATIENT_ID: ("active", "queued")})
    transport = FakeTransport(data_responses(make_raw()))

    def fail_publish(_csv: Path, _patient_id: str) -> bool:
        raise AssertionError("publisher must not run in dry-run")

    code = patient_job.main(
        ["--queued", "--date", NIGHT, "--dry-run"],
        store=store,
        transport=transport,
        publish=fail_publish,
        enc_key=enc_key,
        raw_root=tmp_path / "raw",
        patients_root=tmp_path / "patients",
    )

    assert code == 0
    assert f"{PATIENT_ID} {NIGHT} ok" in capsys.readouterr().out
    assert store.row_status[PATIENT_ID] == ("active", "queued")
    assert store.outcomes == []
    assert store.device_binds == []
    assert (tmp_path / "patients" / PATIENT_ID / f"{NIGHT}.csv").is_file()


def test_cli_main_queued_empty_queue_prints_summary_and_exits_zero(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(patient_job, "DEFAULT_ENV_FILE", tmp_path / "missing.env")

    class FailOnFetchTransport:
        def __call__(self, *_args, **_kwargs):
            raise AssertionError("empty queue must not fetch")

    store = FakeStore([])
    code = patient_job.main(
        ["--queued", "--date", NIGHT],
        store=store,
        transport=FailOnFetchTransport(),
        publish=lambda _csv, _pid: False,
        enc_key=new_enc_key(),
        raw_root=tmp_path / "raw",
        patients_root=tmp_path / "patients",
    )

    captured = capsys.readouterr()
    assert code == 0
    assert "no queued garmin_keys rows" in captured.out
    assert store.outcomes == []
