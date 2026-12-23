"""Offline contract tests for the Garmin Venu 3 recording-night adapter.

Covers fixture validation, 1-minute grid construction, aggregation, bounded
interpolation/hold, long-gap omission, refusal/fallback policy, ``unlabeled``
events, forbidden NaN/blank vitals, deterministic byte-identical output and
acceptance of the CSV by ``publisher.load_csv``. No broker or network.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from garmin import adapter as garmin_adapter

REPO_ROOT = Path(__file__).resolve().parents[1]
PUBLISHER_FILE = REPO_ROOT / "publisher" / "publisher.py"
SAMPLE_FIXTURE = REPO_ROOT / "data" / "garmin" / "sample_night.json"
BASE = datetime(2026, 12, 23, 23, 0, 0, tzinfo=UTC)


def ts(minute: int, second: int = 0) -> str:
    return (BASE + timedelta(minutes=minute, seconds=second)).isoformat().replace("+00:00", "Z")


def sample(minute: int, value: float, second: int = 0) -> dict[str, object]:
    return {"t": ts(minute, second), "v": value}


def _default_channel(v0: float, v1: float, v2: float, end_minute: int) -> list[dict[str, object]]:
    mid = end_minute // 2
    return [sample(0, v0), sample(mid, v1), sample(max(end_minute - 1, 0), v2)]


_UNSET = object()


def make_fixture(
    *,
    end_minute: int = 10,
    spo2_source: str = "samples",
    hrv_source: str = "readings",
    motion_source: str = "absent",
    spo2: object = _UNSET,
    hr: object = _UNSET,
    hrv: object = _UNSET,
    motion: object = _UNSET,
    stages: object = None,
    sleep_start: str | None = None,
    sleep_end: str | None = None,
) -> dict[str, object]:
    channels: dict[str, object] = {
        "spo2": (
            _default_channel(96.0, 95.0, 96.0, end_minute)
            if spo2 is _UNSET
            else spo2
        ),
        "hr": _default_channel(60.0, 58.0, 62.0, end_minute) if hr is _UNSET else hr,
        "hrv": _default_channel(40.0, 42.0, 44.0, end_minute) if hrv is _UNSET else hrv,
    }
    if motion is not _UNSET:
        channels["motion"] = motion
    if stages is not None:
        channels["stages"] = stages
    return {
        "night": "2026-12-23",
        "source": {
            "device": "Garmin Venu 3",
            "method": "sample",
            "sleepStart": sleep_start or ts(0),
            "sleepEnd": sleep_end or ts(end_minute),
            "spo2Source": spo2_source,
            "hrvSource": hrv_source,
            "motionSource": motion_source,
        },
        "channels": channels,
    }


def _load_publisher(monkeypatch):
    """Load publisher.py by path (see test_tier_rules.py on the module clash)."""
    monkeypatch.syspath_prepend(str(REPO_ROOT / "publisher"))
    spec = importlib.util.spec_from_file_location("garmin_test_publisher", PUBLISHER_FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ── Fixture parsing / validation ─────────────────────────────


def test_sample_fixture_is_valid_and_adapts_to_twelve_rows():
    fixture = json.loads(SAMPLE_FIXTURE.read_text(encoding="utf-8"))
    assert fixture["sample"] is True
    result = garmin_adapter.adapt_fixture(fixture)
    assert len(result.rows) == 12
    assert [row["minute"] for row in result.rows] == list(range(12))
    assert result.hrv_source == "readings"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda f: "not-a-dict",
        lambda f: {**f, "night": ""},
        lambda f: {k: v for k, v in f.items() if k != "source"},
        lambda f: {**f, "source": {k: v for k, v in f["source"].items() if k != "sleepStart"}},
        lambda f: {
            **f,
            "source": {**f["source"], "sleepStart": ts(5), "sleepEnd": ts(5)},
        },
        lambda f: {
            **f,
            "source": {**f["source"], "sleepEnd": "not-a-time"},
        },
        lambda f: {**f, "source": {**f["source"], "spo2Source": "nightly"}},
        lambda f: {**f, "source": {**f["source"], "hrvSource": "samples"}},
        lambda f: {**f, "source": {**f["source"], "motionSource": "epochs-only"}},
        lambda f: {**f, "channels": "not-a-dict"},
        lambda f: {**f, "channels": {**f["channels"], "spo2": [{"t": ts(0)}]}},
        lambda f: {**f, "channels": {**f["channels"], "hr": [{"t": ts(0), "v": "60"}]}},
        lambda f: {**f, "channels": {**f["channels"], "hrv": [{"t": "bad", "v": 40.0}]}},
        lambda f: {
            **f,
            "channels": {**f["channels"], "spo2": [{"t": ts(0), "v": math.nan}]},
        },
        lambda f: {
            **f,
            "channels": {
                **f["channels"],
                "stages": [{"start": ts(0), "end": ts(2)}],
            },
        },
    ],
)
def test_malformed_fixture_is_rejected_with_named_error(mutate):
    fixture = mutate(make_fixture())
    with pytest.raises(garmin_adapter.FixtureValidationError):
        garmin_adapter.adapt_fixture(fixture)


# ── Grid construction, aggregation, fill policy ──────────────


def test_grid_spans_sleep_window_and_drops_out_of_window_samples():
    fixture = make_fixture(
        end_minute=6,
        spo2=[sample(-1, 70.0), sample(0, 96.0), sample(5, 95.0), sample(7, 70.0)],
        hr=[sample(-1, 150.0), sample(0, 60.0), sample(5, 62.0), sample(7, 150.0)],
        hrv=[sample(0, 40.0), sample(5, 42.0)],
    )
    result = garmin_adapter.adapt_fixture(fixture)
    assert [row["minute"] for row in result.rows] == list(range(6))
    assert result.rows[0]["spo2"] == 96.0
    assert result.rows[5]["spo2"] == 95.0
    assert result.rows[0]["hr"] == 60.0
    assert result.rows[5]["hr"] == 62.0


def test_aggregation_uses_mean_for_spo2_hr_hrv_and_max_for_motion():
    fixture = make_fixture(
        end_minute=3,
        spo2=[sample(0, 96.0), sample(1, 94.0), sample(1, 96.0, second=30), sample(2, 96.0)],
        hr=[sample(0, 60.0), sample(1, 60.0), sample(1, 64.0, second=30), sample(2, 60.0)],
        hrv=[sample(0, 40.0), sample(1, 40.0), sample(1, 44.0, second=30), sample(2, 40.0)],
        motion_source="epochs",
        motion=[
            sample(0, 0.01),
            sample(1, 0.10, second=5),
            sample(1, 0.40, second=35),
            sample(2, 0.02),
        ],
    )
    rows = garmin_adapter.adapt_fixture(fixture).rows
    assert rows[1]["spo2"] == pytest.approx(95.0)
    assert rows[1]["hr"] == pytest.approx(62.0)
    assert rows[1]["hrv"] == pytest.approx(42.0)
    assert rows[1]["motion"] == pytest.approx(0.40)
    assert rows[0]["motion"] == pytest.approx(0.01)


def test_five_minute_gaps_are_filled_linear_for_hr_and_hold_last_for_spo2_hrv():
    fixture = make_fixture(
        end_minute=13,
        spo2=[sample(0, 96.0), sample(6, 95.0), sample(12, 94.0)],
        hr=[sample(0, 60.0), sample(6, 66.0), sample(12, 72.0)],
        hrv=[sample(0, 40.0), sample(6, 42.0), sample(12, 44.0)],
    )
    rows = garmin_adapter.adapt_fixture(fixture).rows
    assert [row["minute"] for row in rows] == list(range(13))
    assert [row["hr"] for row in rows[:7]] == [60.0, 61.0, 62.0, 63.0, 64.0, 65.0, 66.0]
    assert [row["hr"] for row in rows[7:]] == [67.0, 68.0, 69.0, 70.0, 71.0, 72.0]
    assert [row["spo2"] for row in rows[1:6]] == [96.0] * 5
    assert rows[6]["spo2"] == 95.0
    assert [row["spo2"] for row in rows[7:12]] == [95.0] * 5
    assert rows[12]["spo2"] == 94.0
    assert [row["hrv"] for row in rows[1:6]] == [40.0] * 5
    assert rows[6]["hrv"] == 42.0
    assert [row["hrv"] for row in rows[7:12]] == [42.0] * 5
    assert rows[12]["hrv"] == 44.0


def test_gap_longer_than_five_minutes_omits_rows_for_hr():
    fixture = make_fixture(
        end_minute=10,
        spo2=[sample(0, 96.0), sample(7, 95.0), sample(9, 96.0)],
        hr=[sample(0, 60.0), sample(7, 68.0), sample(8, 68.0), sample(9, 68.0)],
        hrv=[sample(0, 40.0), sample(7, 42.0), sample(9, 44.0)],
    )
    rows = garmin_adapter.adapt_fixture(fixture).rows
    assert [row["minute"] for row in rows] == [0, 7, 8, 9]


def test_hold_last_stops_after_five_missing_minutes():
    hr = [sample(i, 60.0) for i in range(8)]
    hrv = [sample(i, 40.0) for i in range(8)]
    fixture = make_fixture(
        end_minute=8,
        spo2=[sample(0, 96.0), sample(7, 95.0)],
        hr=hr,
        hrv=hrv,
    )
    rows = garmin_adapter.adapt_fixture(fixture).rows
    assert [row["minute"] for row in rows] == [0, 1, 2, 3, 4, 5, 7]
    assert rows[5]["spo2"] == 96.0
    assert rows[-1]["spo2"] == 95.0


def test_gaps_at_window_edges_are_not_extrapolated():
    fixture = make_fixture(
        end_minute=8,
        spo2=[sample(2, 96.0), sample(5, 95.0)],
        hr=[sample(2, 60.0), sample(5, 63.0)],
        hrv=[sample(2, 40.0), sample(5, 42.0)],
    )
    rows = garmin_adapter.adapt_fixture(fixture).rows
    # Leading minutes 0-1 have no prior value; trailing hold beyond 5 min is
    # bounded, and HR never extrapolates past its last sample.
    assert [row["minute"] for row in rows] == [2, 3, 4, 5]
    assert [row["hr"] for row in rows] == [60.0, 61.0, 62.0, 63.0]


# ── Refusal / fallback policy ────────────────────────────────


def test_summary_only_spo2_refuses_night():
    fixture = make_fixture(spo2_source="summary")
    with pytest.raises(garmin_adapter.SummaryOnlySpO2Error):
        garmin_adapter.adapt_fixture(fixture)


def test_absent_spo2_refuses_night():
    fixture = make_fixture(spo2_source="absent", spo2=[])
    with pytest.raises(garmin_adapter.MissingVitalError):
        garmin_adapter.adapt_fixture(fixture)


def test_absent_hr_refuses_night():
    fixture = make_fixture(hr=[])
    with pytest.raises(garmin_adapter.MissingVitalError, match="HR"):
        garmin_adapter.adapt_fixture(fixture)
    omit_hr = make_fixture()
    del omit_hr["channels"]["hr"]
    with pytest.raises(garmin_adapter.MissingVitalError, match="HR"):
        garmin_adapter.adapt_fixture(omit_hr)


def test_absent_hrv_refuses_without_allow_fallback():
    fixture = make_fixture(hrv_source="absent", hrv=[])
    with pytest.raises(garmin_adapter.MissingVitalError, match="--allow-fallback"):
        garmin_adapter.adapt_fixture(fixture)


def test_allow_fallback_uses_constant_35_and_flags_source(tmp_path, capsys):
    fixture = make_fixture(hrv_source="absent", hrv=[])
    input_path = tmp_path / "night.json"
    output_path = tmp_path / "night.csv"
    input_path.write_text(json.dumps(fixture), encoding="utf-8")

    assert garmin_adapter.main(["--input", str(input_path), "--output", str(output_path)]) != 0
    assert not output_path.exists()

    code = garmin_adapter.main(
        ["--input", str(input_path), "--output", str(output_path), "--allow-fallback"]
    )
    assert code == 0
    assert "hrvSource: fallback-35" in capsys.readouterr().err
    df = pd.read_csv(output_path)
    assert (df["hrv"] == 35.0).all()
    assert (df["event"] == "unlabeled").all()


def test_allow_fallback_also_covers_empty_readings_channel():
    fixture = make_fixture(hrv_source="readings", hrv=[])
    result = garmin_adapter.adapt_fixture(fixture, allow_fallback=True)
    assert result.hrv_source == "fallback-35"
    assert all(row["hrv"] == 35.0 for row in result.rows)


def test_nightly_summary_hrv_holds_single_value_and_flags_source(tmp_path, capsys):
    fixture = make_fixture(
        hrv_source="nightly-summary",
        hrv=[sample(3, 41.5)],
    )
    result = garmin_adapter.adapt_fixture(fixture)
    assert result.hrv_source == "nightly-summary"
    assert len(result.rows) == 10
    assert [row["hrv"] for row in result.rows] == [41.5] * 10

    input_path = tmp_path / "night.json"
    output_path = tmp_path / "night.csv"
    input_path.write_text(json.dumps(fixture), encoding="utf-8")
    assert garmin_adapter.main(["--input", str(input_path), "--output", str(output_path)]) == 0
    assert "hrvSource: nightly-summary" in capsys.readouterr().err


def test_nightly_summary_without_hrv_values_refuses():
    fixture = make_fixture(hrv_source="nightly-summary", hrv=[])
    with pytest.raises(garmin_adapter.MissingVitalError):
        garmin_adapter.adapt_fixture(fixture)


def test_absent_motion_defaults_to_zero():
    fixture = make_fixture(motion_source="absent")
    result = garmin_adapter.adapt_fixture(fixture)
    assert [row["motion"] for row in result.rows] == [0.0] * 10

    no_channel = make_fixture()
    assert all(row["motion"] == 0.0 for row in garmin_adapter.adapt_fixture(no_channel).rows)


# ── Output contract / determinism / publisher acceptance ─────


def test_event_is_unlabeled_for_every_row_and_never_fabricates_apnea(tmp_path):
    output_path = tmp_path / "sample.csv"
    result = garmin_adapter.adapt_file(SAMPLE_FIXTURE, output_path)
    assert result.rows
    text = output_path.read_text(encoding="utf-8")
    assert "apnea" not in text
    df = pd.read_csv(output_path)
    assert set(df["event"]) == {"unlabeled"}


def test_output_has_no_nan_or_blank_vitals(tmp_path):
    output_path = tmp_path / "sample.csv"
    garmin_adapter.adapt_file(SAMPLE_FIXTURE, output_path)
    df = pd.read_csv(output_path)
    assert list(df.columns) == ["minute", "spo2", "hr", "hrv", "motion", "event"]
    assert not df.isna().any().any()
    assert not (df[["minute", "spo2", "hr", "hrv", "motion"]] == "").any().any()
    for column in ("minute", "spo2", "hr", "hrv", "motion"):
        assert all(math.isfinite(float(v)) for v in df[column])


def test_long_gap_never_emits_blank_or_nan_rows(tmp_path):
    fixture = make_fixture(
        end_minute=10,
        spo2=[sample(0, 96.0), sample(7, 95.0), sample(9, 96.0)],
        hr=[sample(0, 60.0), sample(7, 68.0), sample(8, 68.0), sample(9, 68.0)],
        hrv=[sample(0, 40.0), sample(7, 42.0), sample(9, 44.0)],
    )
    input_path = tmp_path / "gap.json"
    output_path = tmp_path / "gap.csv"
    input_path.write_text(json.dumps(fixture), encoding="utf-8")
    assert garmin_adapter.main(["--input", str(input_path), "--output", str(output_path)]) == 0
    df = pd.read_csv(output_path)
    assert not df.isna().any().any()
    assert df["minute"].tolist() == [0, 7, 8, 9]


def test_output_is_byte_identical_and_sha256_pinned(tmp_path):
    first = tmp_path / "one.csv"
    second = tmp_path / "two.csv"
    garmin_adapter.adapt_file(SAMPLE_FIXTURE, first)
    garmin_adapter.adapt_file(SAMPLE_FIXTURE, second)
    assert first.read_bytes() == second.read_bytes()
    assert first.read_bytes() == garmin_adapter.render_csv(
        garmin_adapter.adapt_file(SAMPLE_FIXTURE, tmp_path / "render.csv").rows
    ).encode("utf-8")
    digest = hashlib.sha256(first.read_bytes()).hexdigest()
    assert digest == "22aa93e8e8ab7548057621abcd9e1e5694a16245c98e5ae67e0e607f29800aa7"


def test_output_header_matches_synthetic_dataset_contract():
    header = garmin_adapter.render_csv(garmin_adapter.adapt_fixture(
        json.loads(SAMPLE_FIXTURE.read_text(encoding="utf-8"))
    ).rows).splitlines()[0]
    synthetic_header = (
        REPO_ROOT / "data" / "sleep_data_realistic.csv"
    ).read_text(encoding="utf-8").splitlines()[0]
    assert header == synthetic_header == "minute,spo2,hr,hrv,motion,event"


def test_output_csv_is_accepted_by_publisher_load_csv(tmp_path, monkeypatch):
    output_path = tmp_path / "sample.csv"
    garmin_adapter.adapt_file(SAMPLE_FIXTURE, output_path)
    publisher = _load_publisher(monkeypatch)
    df = publisher.load_csv(output_path)
    assert list(df.columns) == ["minute", "spo2", "hr", "hrv", "motion", "event"]
    assert len(df) == 12
    assert not df.isna().any().any()
    assert "hrv" in df.columns


def test_refusal_cli_exits_nonzero_with_named_error(tmp_path, capsys):
    fixture = make_fixture(spo2_source="summary")
    input_path = tmp_path / "summary.json"
    output_path = tmp_path / "summary.csv"
    input_path.write_text(json.dumps(fixture), encoding="utf-8")
    code = garmin_adapter.main(["--input", str(input_path), "--output", str(output_path)])
    captured = capsys.readouterr()
    assert code != 0
    assert "SummaryOnlySpO2Error" in captured.err
    assert not output_path.exists()


def test_empty_night_after_window_filtering_raises_named_error():
    fixture = make_fixture(
        end_minute=5,
        spo2=[sample(10, 96.0)],
        hr=[sample(10, 60.0)],
        hrv=[sample(10, 40.0)],
    )
    with pytest.raises(garmin_adapter.EmptyNightError):
        garmin_adapter.adapt_fixture(fixture)


def test_motion_present_but_missing_minute_defaults_to_zero():
    fixture = make_fixture(
        motion_source="epochs",
        motion=[sample(2, 0.25)],
    )
    rows = garmin_adapter.adapt_fixture(fixture).rows
    assert rows[2]["motion"] == pytest.approx(0.25)
    assert rows[0]["motion"] == 0.0
    assert rows[5]["motion"] == 0.0
