"""Offline tests for post-hoc CIQ sleep labelling from Garmin dailySleep."""

from __future__ import annotations

import builtins
import csv
import io
import json
import sys
import types
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from garmin import ciq_sleep_label as label

START = datetime(2026, 12, 22, 23, 0, tzinfo=UTC)
END = datetime(2026, 12, 23, 7, 0, tzinfo=UTC)


def iso(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def raw_daily_sleep(start: datetime = START, end: datetime = END) -> dict[str, Any]:
    return {
        "calendarDate": "2026-12-23",
        "sleepStartTimestampGMT": ms(start),
        "sleepEndTimestampGMT": ms(end),
        "sleepTimeSeconds": int((end - start).total_seconds()),
    }


def normalised_fixture(start: datetime = START, end: datetime = END) -> dict[str, Any]:
    return {
        "night": "2026-12-23",
        "source": {
            "device": "Garmin Venu 3",
            "method": "personal-api",
            "sleepStart": iso(start),
            "sleepEnd": iso(end),
            "spo2Source": "samples",
            "hrvSource": "readings",
            "motionSource": "absent",
        },
        "channels": {"spo2": [], "hr": [], "hrv": [], "motion": [], "stages": []},
    }


def write_csv(
    path: Path,
    fieldnames: list[str],
    rows: list[dict[str, Any]],
) -> Path:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return path


# ── Phase rule / timezone handling ───────────────────────────


def test_phase_boundaries_are_start_inclusive_end_exclusive():
    assert label.classify_phase(START - timedelta(seconds=1), START, END) == "awake"
    assert label.classify_phase(START, START, END) == "sleep"
    assert label.classify_phase(START + timedelta(hours=4), START, END) == "sleep"
    assert label.classify_phase(END - timedelta(seconds=1), START, END) == "sleep"
    assert label.classify_phase(END, START, END) == "awake"


def test_row_timestamps_handle_offsets_utc_and_naive_values():
    parsed = label.parse_row_ts("2026-12-22T18:00:00-05:00")
    assert parsed == START
    assert parsed.tzinfo is not None
    assert label.classify_phase(parsed, START, END) == "sleep"
    # Same wall clock without an offset would be awake; offset conversion proves UTC.
    assert label.classify_phase(label.parse_row_ts("2026-12-22T18:00:00"), START, END) == "awake"
    assert label.classify_phase(label.parse_row_ts("2026-12-22 23:30:00+00"), START, END) == "sleep"
    assert label.classify_phase(label.parse_row_ts("2026-12-23T07:00:00"), START, END) == "awake"
    assert label.parse_row_ts("2026-12-23T07:00:00").tzinfo is UTC
    with pytest.raises(label.SleepLabelError):
        label.parse_row_ts("")


def test_psycopg_datetime_row_ts_is_normalised_to_utc():
    offset = datetime(2026, 12, 23, 6, 0, tzinfo=timezone(timedelta(hours=5)))
    parsed = label.parse_row_ts(offset)
    assert parsed.tzinfo is UTC
    assert parsed == datetime(2026, 12, 23, 1, 0, tzinfo=UTC)


# ── Sleep window parsing ─────────────────────────────────────


def test_raw_daily_sleep_ms_and_normalised_fixture_auto_detect():
    assert label.load_sleep_window_from_data(raw_daily_sleep()) == (START, END)
    assert label.load_sleep_window_from_data(normalised_fixture()) == (START, END)


def test_sleep_window_file_supports_both_json_shapes(tmp_path):
    raw_path = tmp_path / "sleep.json"
    raw_path.write_text(json.dumps(raw_daily_sleep()), encoding="utf-8")
    fixture_path = tmp_path / "2026-12-23.json"
    fixture_path.write_text(json.dumps(normalised_fixture()), encoding="utf-8")
    assert label.load_sleep_window_file(raw_path) == (START, END)
    assert label.load_sleep_window_file(fixture_path) == (START, END)


@pytest.mark.parametrize(
    ("payload", "match"),
    [
        ({"calendarDate": "2026-12-23"}, "has neither"),
        ({"sleepStartTimestampGMT": ms(START)}, "missing numeric sleepEndTimestampGMT"),
        ({"sleepStartTimestampGMT": str(ms(START)), "sleepEndTimestampGMT": ms(END)}, "numeric"),
        (
            {"sleepStartTimestampGMT": ms(END), "sleepEndTimestampGMT": ms(START)},
            "invalid sleep window",
        ),
        ({"source": {"sleepStart": iso(START)}}, "missing sleepStart or sleepEnd"),
        (
            {"source": {"sleepStart": iso(END), "sleepEnd": iso(END)}},
            "invalid sleep window",
        ),
    ],
)
def test_bad_sleep_window_payloads_raise(payload, match):
    with pytest.raises(label.SleepLabelError, match=match):
        label.load_sleep_window_from_data(payload)


def test_bad_sleep_json_file_raises(tmp_path, capsys):
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not json", encoding="utf-8")
    with pytest.raises(label.SleepLabelError, match="not valid JSON"):
        label.load_sleep_window_file(bad_json)
    with pytest.raises(label.SleepLabelError, match="could not read"):
        label.load_sleep_window_file(tmp_path / "missing.json")
    code = label.main(["--rows-csv", str(tmp_path / "rows.csv"), "--daily-sleep", str(bad_json)])
    assert code == 2
    assert "SleepLabelError" in capsys.readouterr().err


# ── CSV path and summary ─────────────────────────────────────


def _labelled_columns() -> list[str]:
    return ["seq", "ts", "spo2", "heart_rate", "hrv", "motion", "event", "tier", "qos"]


def _sample_rows() -> list[dict[str, Any]]:
    return [
        {
            "seq": 1,
            "ts": iso(START - timedelta(minutes=30)),
            "spo2": 95.0,
            "heart_rate": 80.0,
            "hrv": 30.0,
            "motion": 0.05,
            "event": "unlabeled",
            "tier": "Normal",
            "qos": 0,
        },
        {
            "seq": 2,
            "ts": iso(START),
            "spo2": 96.0,
            "heart_rate": 60.0,
            "hrv": 40.0,
            "motion": 0.01,
            "event": "unlabeled",
            "tier": "Background",
            "qos": 0,
        },
        {
            "seq": 3,
            "ts": iso(START + timedelta(hours=2)),
            "spo2": 97.0,
            "heart_rate": 58.0,
            "hrv": 44.0,
            "motion": 0.0,
            "event": "unlabeled",
            "tier": "Background",
            "qos": 0,
        },
        {
            "seq": 4,
            "ts": iso(END),
            "spo2": 93.0,
            "heart_rate": 90.0,
            "hrv": 26.0,
            "motion": 0.2,
            "event": "unlabeled",
            "tier": "Normal",
            "qos": 0,
        },
    ]


def test_cli_csv_output_preserves_columns_and_appends_phase(tmp_path, capsys):
    rows_path = write_csv(tmp_path / "rows.csv", _labelled_columns(), _sample_rows())
    sleep_path = tmp_path / "sleep.json"
    sleep_path.write_text(json.dumps(raw_daily_sleep()), encoding="utf-8")
    out_path = tmp_path / "out" / "labelled.csv"

    code = label.main(
        [
            "--rows-csv",
            str(rows_path),
            "--daily-sleep",
            str(sleep_path),
            "--out",
            str(out_path),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "rows: 4 (sleep=2, awake=2)" in captured.out
    assert "sleep: n=2 hr=59.0 hrv=42.0 spo2=96.5" in captured.out
    assert "awake: n=2 hr=85.0 hrv=28.0 spo2=94.0" in captured.out
    assert captured.err == ""

    raw_bytes = out_path.read_bytes()
    assert b"\r\n" not in raw_bytes
    rows = list(csv.DictReader(io.StringIO(raw_bytes.decode("utf-8"))))
    assert list(rows[0].keys()) == _labelled_columns() + ["phase"]
    assert [row["seq"] for row in rows] == ["1", "2", "3", "4"]
    assert [row["phase"] for row in rows] == ["awake", "sleep", "sleep", "awake"]
    assert {row["event"] for row in rows} == {"unlabeled"}
    # CSV input strings are echoed verbatim; phase is the only added column.
    assert rows[0]["ts"] == _sample_rows()[0]["ts"]
    assert rows[0]["spo2"] == "95.0"
    assert rows[0]["tier"] == "Normal"


def test_cli_default_stdout_csv_and_stderr_summary_with_hr_alias(tmp_path, capsys):
    fieldnames = ["seq", "ts", "spo2", "hr", "hrv", "motion", "event"]
    rows = [
        {
            "seq": 1,
            "ts": iso(START + timedelta(hours=1)),
            "spo2": 96.0,
            "hr": 60.0,
            "hrv": 40.0,
            "motion": 0.02,
            "event": "unlabeled",
        },
        {
            "seq": 2,
            "ts": "2026-12-22T18:30:00-05:00",  # 23:30Z, inside the window
            "spo2": 95.0,
            "hr": 62.0,
            "hrv": 44.0,
            "motion": 0.01,
            "event": "unlabeled",
        },
        {
            "seq": 3,
            "ts": "2026-12-23 08:00:00+00",
            "spo2": 94.0,
            "hr": 80.0,
            "hrv": 30.0,
            "motion": 0.1,
            "event": "unlabeled",
        },
    ]
    rows_path = write_csv(tmp_path / "rows.csv", fieldnames, rows)
    sleep_path = tmp_path / "fixture.json"
    sleep_path.write_text(json.dumps(normalised_fixture()), encoding="utf-8")

    code = label.main(["--rows-csv", str(rows_path), "--daily-sleep", str(sleep_path)])
    captured = capsys.readouterr()
    assert code == 0
    parsed = list(csv.DictReader(io.StringIO(captured.out)))
    assert [row["phase"] for row in parsed] == ["sleep", "sleep", "awake"]
    assert all(row["event"] == "unlabeled" for row in parsed)
    assert "rows: 3 (sleep=2, awake=1)" in captured.err
    assert "sleep: n=2 hr=61.0 hrv=42.0 spo2=95.5" in captured.err
    assert "awake: n=1 hr=80.0 hrv=30.0 spo2=94.0" in captured.err
    assert "rows:" not in captured.out


def test_cli_explicit_window_and_timezone_offsets(tmp_path, capsys):
    rows_path = write_csv(
        tmp_path / "rows.csv",
        ["seq", "ts", "spo2", "heart_rate", "hrv", "motion", "event"],
        [
            {
                "seq": 1,
                "ts": "2026-12-22T18:00:00-05:00",  # exactly START (23:00Z)
                "spo2": 96.0,
                "heart_rate": 60.0,
                "hrv": 40.0,
                "motion": 0.0,
                "event": "unlabeled",
            },
            {
                "seq": 2,
                "ts": "2026-12-23T00:00:00Z",  # end boundary -> awake
                "spo2": 96.0,
                "heart_rate": 60.0,
                "hrv": 40.0,
                "motion": 0.0,
                "event": "unlabeled",
            },
        ],
    )
    out_path = tmp_path / "out.csv"
    code = label.main(
        [
            "--rows-csv",
            str(rows_path),
            "--sleep-start",
            "2026-12-22T18:00:00-05:00",
            "--sleep-end",
            "2026-12-22T18:00:00-05:00",  # placeholder replaced below
            "--out",
            str(out_path),
        ]
    )
    assert code == 2
    assert "invalid sleep window" in capsys.readouterr().err

    code = label.main(
        [
            "--rows-csv",
            str(rows_path),
            "--sleep-start",
            "2026-12-22T18:00:00-05:00",
            "--sleep-end",
            "2026-12-23T00:00:00Z",
            "--out",
            str(out_path),
        ]
    )
    assert code == 0
    rows = list(csv.DictReader(io.StringIO(out_path.read_text(encoding="utf-8"))))
    assert [row["phase"] for row in rows] == ["sleep", "awake"]


def test_all_awake_summary_shows_na_for_empty_phase(tmp_path, capsys):
    rows_path = write_csv(
        tmp_path / "rows.csv",
        ["seq", "ts", "spo2", "heart_rate", "hrv", "motion", "event"],
        [
            {
                "seq": 1,
                "ts": "2026-12-23T08:05:32+00:00",
                "spo2": 95.0,
                "heart_rate": 82.0,
                "hrv": 37.1,
                "motion": 0.03,
                "event": "unlabeled",
            }
        ],
    )
    code = label.main(
        [
            "--rows-csv",
            str(rows_path),
            "--sleep-start",
            "2026-12-22T23:00:00Z",
            "--sleep-end",
            "2026-12-23T07:00:00Z",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "rows: 1 (sleep=0, awake=1)" in captured.err
    assert "sleep: n=0 hr=n/a hrv=n/a spo2=n/a" in captured.err
    assert "awake: n=1 hr=82.0 hrv=37.1 spo2=95.0" in captured.err


# ── Errors / CLI validation ──────────────────────────────────


def test_missing_window_and_argument_errors_exit_2(tmp_path, capsys):
    rows_path = write_csv(tmp_path / "rows.csv", ["seq", "ts"], [{"seq": 1, "ts": iso(START)}])
    code = label.main(["--rows-csv", str(rows_path)])
    captured = capsys.readouterr()
    assert code == 2
    assert "SleepLabelError" in captured.err
    assert "missing sleep window" in captured.err
    assert captured.out == ""

    code = label.main(["--rows-csv", str(rows_path), "--sleep-start", iso(START)])
    assert code == 2
    assert "provided together" in capsys.readouterr().err

    code = label.main(["--sleep-start", iso(START), "--sleep-end", iso(END)])
    assert code == 2
    assert "no input rows" in capsys.readouterr().err

    code = label.main(
        [
            "--rows-csv",
            str(rows_path),
            "--session-id",
            "00000000-0000-0000-0000-000000000004",
            "--sleep-start",
            iso(START),
            "--sleep-end",
            iso(END),
        ]
    )
    assert code == 2
    assert "not both" in capsys.readouterr().err

    with pytest.raises(SystemExit) as excinfo:
        label.main(["--rows-csv", str(rows_path), "--dry-run"])
    assert excinfo.value.code == 2  # argparse exits on unknown flags
    assert "unrecognized arguments" in capsys.readouterr().err


def test_rows_csv_validation_errors(tmp_path, capsys):
    no_ts = write_csv(tmp_path / "no_ts.csv", ["seq", "spo2"], [{"seq": 1, "spo2": 95}])
    code = label.main(
        [
            "--rows-csv",
            str(no_ts),
            "--sleep-start",
            iso(START),
            "--sleep-end",
            iso(END),
        ]
    )
    assert code == 2
    assert "missing required column" in capsys.readouterr().err

    empty = tmp_path / "empty.csv"
    empty.write_text("", encoding="utf-8")
    code = label.main(
        [
            "--rows-csv",
            str(empty),
            "--sleep-start",
            iso(START),
            "--sleep-end",
            iso(END),
        ]
    )
    assert code == 2
    assert "no header" in capsys.readouterr().err

    missing = tmp_path / "absent.csv"
    code = label.main(
        [
            "--rows-csv",
            str(missing),
            "--sleep-start",
            iso(START),
            "--sleep-end",
            iso(END),
        ]
    )
    assert code == 2
    assert "not found" in capsys.readouterr().err

    bad_ts = write_csv(
        tmp_path / "bad_ts.csv", ["seq", "ts"], [{"seq": 1, "ts": "not-a-time"}]
    )
    code = label.main(
        [
            "--rows-csv",
            str(bad_ts),
            "--sleep-start",
            iso(START),
            "--sleep-end",
            iso(END),
        ]
    )
    captured = capsys.readouterr()
    assert code == 2
    assert "row 1" in captured.err
    assert "not a valid ISO-8601" in captured.err


def test_header_only_csv_is_zero_rows(tmp_path, capsys):
    rows_path = write_csv(tmp_path / "rows.csv", ["seq", "ts"], [])
    code = label.main(
        [
            "--rows-csv",
            str(rows_path),
            "--sleep-start",
            iso(START),
            "--sleep-end",
            iso(END),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out.strip() == "seq,ts,phase"
    assert "rows: 0 (sleep=0, awake=0)" in captured.err


def test_json_list_single_daily_sleep_is_accepted():
    assert label.load_sleep_window_from_data([raw_daily_sleep()]) == (START, END)
    with pytest.raises(label.SleepLabelError, match="single-element list"):
        label.load_sleep_window_from_data([raw_daily_sleep(), raw_daily_sleep()])


# ── Database path (fake psycopg2; no server) ─────────────────


class _FakePgError(Exception):
    pass


class _FakeCursor:
    def __init__(self, rows: list[tuple[Any, ...]], log: list[tuple[str, tuple[Any, ...]]]):
        self._rows = rows
        self._log = log

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql: str, params: tuple[Any, ...]) -> None:
        self._log.append((sql, params))

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows


class _FakeConn:
    def __init__(self, rows: list[tuple[Any, ...]], log: list[tuple[str, tuple[Any, ...]]]):
        self._rows = rows
        self._log = log
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def cursor(self):
        return _FakeCursor(self._rows, self._log)

    def close(self) -> None:
        self.closed = True


def test_db_path_queries_readings_and_formats_rows(monkeypatch):
    log: list[tuple[str, tuple[Any, ...]]] = []
    raw_rows = [
        (
            1,
            datetime(2026, 12, 22, 22, 30, tzinfo=UTC),
            None,
            95.0,
            80.0,
            30.0,
            0.05,
            "Normal",
            0,
        ),
        (
            2,
            datetime(2026, 12, 23, 1, 0, tzinfo=UTC),
            datetime(2026, 12, 23, 1, 0, tzinfo=UTC),
            96.0,
            60.0,
            40.0,
            0.01,
            "Background",
            0,
        ),
    ]
    conns: list[_FakeConn] = []

    def connect(dsn: str, **kwargs: Any) -> _FakeConn:
        assert dsn == "postgresql://test/db"
        assert kwargs == {"connect_timeout": 5}
        conn = _FakeConn(raw_rows, log)
        conns.append(conn)
        return conn

    fake_module = types.SimpleNamespace(Error=_FakePgError, connect=connect)
    monkeypatch.setitem(sys.modules, "psycopg2", fake_module)

    fieldnames, rows = label.load_rows_db(
        "00000000-0000-0000-0000-000000000004", "postgresql://test/db"
    )
    assert fieldnames == list(label.DB_COLUMNS)
    assert len(log) == 1
    sql, params = log[0]
    assert "FROM readings" in sql
    assert "WHERE session_id = %s" in sql
    assert "ORDER BY seq" in sql
    assert params == ("00000000-0000-0000-0000-000000000004",)
    assert conns[0].closed is True
    assert [row["ts"] for row in rows] == ["2026-12-22T22:30:00Z", "2026-12-23T01:00:00Z"]
    assert rows[0]["published_at"] == ""
    assert rows[1]["published_at"] == "2026-12-23T01:00:00Z"
    assert rows[0]["heart_rate"] == "80.0"
    assert rows[0]["qos"] == "0"


def test_db_path_cli_end_to_end_with_fake_driver(monkeypatch, tmp_path, capsys):
    raw_rows = [
        (
            1,
            datetime(2026, 12, 22, 23, 30, tzinfo=UTC),
            datetime(2026, 12, 22, 23, 30, tzinfo=UTC),
            96.0,
            60.0,
            40.0,
            0.0,
            "Background",
            0,
        )
    ]
    log: list[tuple[str, tuple[Any, ...]]] = []
    fake_module = types.SimpleNamespace(
        Error=_FakePgError,
        connect=lambda dsn, **kwargs: _FakeConn(raw_rows, log),
    )
    monkeypatch.setitem(sys.modules, "psycopg2", fake_module)
    sleep_path = tmp_path / "sleep.json"
    sleep_path.write_text(json.dumps(normalised_fixture()), encoding="utf-8")
    out_path = tmp_path / "labelled.csv"

    code = label.main(
        [
            "--session-id",
            "00000000-0000-0000-0000-000000000004",
            "--database-url",
            "postgresql://test/db",
            "--daily-sleep",
            str(sleep_path),
            "--out",
            str(out_path),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "sleep: n=1" in captured.out
    parsed = list(csv.DictReader(io.StringIO(out_path.read_text(encoding="utf-8"))))
    assert parsed[0]["phase"] == "sleep"
    assert parsed[0]["ts"] == "2026-12-22T23:30:00Z"


def test_db_path_errors_are_named(monkeypatch, tmp_path, capsys):
    with pytest.raises(label.SleepLabelError, match="UUID"):
        label.load_rows_db("not-a-uuid", "postgresql://test/db")

    monkeypatch.setitem(sys.modules, "psycopg2", None)
    with pytest.raises(label.SleepLabelError, match="psycopg2 is required"):
        label.load_rows_db("00000000-0000-0000-0000-000000000004", "postgresql://test/db")

    def failing_connect(dsn: str, **kwargs: Any):
        raise _FakePgError("connection refused")

    fake_module = types.SimpleNamespace(Error=_FakePgError, connect=failing_connect)
    monkeypatch.setitem(sys.modules, "psycopg2", fake_module)
    with pytest.raises(label.SleepLabelError, match="could not connect"):
        label.load_rows_db("00000000-0000-0000-0000-000000000004", "postgresql://test/db")

    sleep_path = tmp_path / "sleep.json"
    sleep_path.write_text(json.dumps(normalised_fixture()), encoding="utf-8")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    code = label.main(
        [
            "--session-id",
            "00000000-0000-0000-0000-000000000004",
            "--daily-sleep",
            str(sleep_path),
        ]
    )
    assert code == 2
    assert "--database-url is required" in capsys.readouterr().err


def test_database_url_env_fallback(monkeypatch):
    seen: list[str] = []
    monkeypatch.setenv("DATABASE_URL", "postgresql://env/db")
    monkeypatch.setitem(
        sys.modules,
        "psycopg2",
        types.SimpleNamespace(
            Error=_FakePgError,
            connect=lambda dsn, **kwargs: seen.append(dsn) or _FakeConn([], []),
        ),
    )
    label.load_rows_db("00000000-0000-0000-0000-000000000004", "postgresql://env/db")
    assert seen == ["postgresql://env/db"]


def test_import_does_not_require_psycopg2(monkeypatch):
    # The CSV path stays stdlib-only: importing the module succeeds even when
    # psycopg2 cannot be imported.
    monkeypatch.setitem(sys.modules, "psycopg2", None)
    original_import = builtins.__import__

    def guarded(name: str, *args: Any, **kwargs: Any):
        if name == "psycopg2":
            raise ImportError("blocked")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded)
    import importlib

    module = importlib.reload(label)
    assert hasattr(module, "main")
