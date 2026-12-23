"""Normalise a redacted Garmin Venu 3 night fixture into a minute-level CSV.

The CSV matches the publisher's input contract
(``minute, spo2, hr, hrv, motion, event``, see ``docs/DATA_MODEL.md``).
The adapter only resamples, fills and refuses; it never fabricates apnea
labels or spreads a nightly summary across the night as if it were samples.
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# Max consecutive missing minutes the adapter will fill. Beyond this the
# minute is left as a gap (no row emitted) — the honest failure mode that the
# nightly AI coverage gate then rejects.
MAX_FILL_MINUTES = 5

# Publisher's documented constant HRV fallback (publisher/publisher.py).
FALLBACK_HRV_MS = 35.0

UNLABELED_EVENT = "unlabeled"

CSV_COLUMNS = ("minute", "spo2", "hr", "hrv", "motion", "event")

SPO2_SOURCES = frozenset({"samples", "summary", "absent"})
HRV_SOURCES = frozenset({"readings", "nightly-summary", "absent"})
MOTION_SOURCES = frozenset({"epochs", "absent"})


class AdapterError(Exception):
    """Base class for named adapter refusals and validation failures."""


class FixtureValidationError(AdapterError):
    """The fixture does not match the documented input shape."""


class SummaryOnlySpO2Error(AdapterError):
    """SpO2 is summary-only; refusing rather than spreading one value."""


class MissingVitalError(AdapterError):
    """A required vital channel is absent or empty."""


class EmptyNightError(AdapterError):
    """No minute in the sleep window has complete numeric vitals."""


@dataclass(frozen=True)
class AdapterResult:
    """Outcome of one fixture adaptation."""

    night: str
    hrv_source: str
    rows: tuple[dict[str, Any], ...]


def _parse_time(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise FixtureValidationError(f"{field} must be an ISO-8601 string")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise FixtureValidationError(f"{field} is not a valid ISO-8601 time: {value!r}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _validate_samples(channel: str, samples: Any) -> list[tuple[datetime, float]]:
    if not isinstance(samples, list):
        raise FixtureValidationError(f"channels.{channel} must be a list")
    parsed: list[tuple[datetime, float]] = []
    for idx, sample in enumerate(samples):
        if not isinstance(sample, dict) or "t" not in sample or "v" not in sample:
            raise FixtureValidationError(
                f"channels.{channel}[{idx}] must be an object with 't' and 'v'"
            )
        t = _parse_time(sample["t"], f"channels.{channel}[{idx}].t")
        v = sample["v"]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise FixtureValidationError(
                f"channels.{channel}[{idx}].v must be a finite number"
            )
        parsed.append((t, float(v)))
    return parsed


def validate_fixture(fixture: Any) -> dict[str, Any]:
    """Validate the fixture shape and return normalised parsed channels.

    Raises:
        FixtureValidationError: on any structural or value-shape mismatch.
    """
    if not isinstance(fixture, dict):
        raise FixtureValidationError("fixture root must be a JSON object")

    night = fixture.get("night")
    if not isinstance(night, str) or not night.strip():
        raise FixtureValidationError("night must be a non-empty string")

    source = fixture.get("source")
    if not isinstance(source, dict):
        raise FixtureValidationError("source must be an object")

    for key in ("sleepStart", "sleepEnd"):
        if key not in source:
            raise FixtureValidationError(f"source.{key} is required")

    sleep_start = _parse_time(source["sleepStart"], "source.sleepStart")
    sleep_end = _parse_time(source["sleepEnd"], "source.sleepEnd")
    if sleep_end <= sleep_start:
        raise FixtureValidationError("source.sleepEnd must be after source.sleepStart")

    for key, allowed in (
        ("spo2Source", SPO2_SOURCES),
        ("hrvSource", HRV_SOURCES),
        ("motionSource", MOTION_SOURCES),
    ):
        if key not in source:
            raise FixtureValidationError(f"source.{key} is required")
        if source[key] not in allowed:
            raise FixtureValidationError(
                f"source.{key} must be one of {sorted(allowed)}, got {source[key]!r}"
            )

    for key in ("device", "method"):
        if key in source and not isinstance(source[key], str):
            raise FixtureValidationError(f"source.{key} must be a string")

    channels = fixture.get("channels")
    if not isinstance(channels, dict):
        raise FixtureValidationError("channels must be an object")

    parsed_channels: dict[str, list[tuple[datetime, float]]] = {}
    for channel in ("spo2", "hr", "hrv", "motion"):
        if channel in channels and channels[channel] is not None:
            parsed_channels[channel] = _validate_samples(channel, channels[channel])

    stages = channels.get("stages")
    if stages is not None:
        if not isinstance(stages, list):
            raise FixtureValidationError("channels.stages must be a list")
        for idx, stage in enumerate(stages):
            if not isinstance(stage, dict):
                raise FixtureValidationError(f"channels.stages[{idx}] must be an object")
            _parse_time(stage.get("start"), f"channels.stages[{idx}].start")
            _parse_time(stage.get("end"), f"channels.stages[{idx}].end")
            if not isinstance(stage.get("stage"), str) or not stage["stage"].strip():
                raise FixtureValidationError(
                    f"channels.stages[{idx}].stage must be a non-empty string"
                )

    return {
        "night": night,
        "sleep_start": sleep_start,
        "sleep_end": sleep_end,
        "spo2_source": source["spo2Source"],
        "hrv_source": source["hrvSource"],
        "motion_source": source["motionSource"],
        "channels": parsed_channels,
    }


def _floor_minute(dt: datetime) -> datetime:
    return dt.replace(second=0, microsecond=0)


def _bucket_samples(
    samples: list[tuple[datetime, float]],
    sleep_start: datetime,
    sleep_end: datetime,
    grid_start: datetime,
    bucket_count: int,
    reducer: str,
) -> list[float | None]:
    buckets: list[list[float]] = [[] for _ in range(bucket_count)]
    for t, v in samples:
        # Samples outside the sleep window are dropped: no extrapolation
        # past the window edges.
        if t < sleep_start or t >= sleep_end:
            continue
        idx = int((t - grid_start).total_seconds() // 60)
        if 0 <= idx < bucket_count:
            buckets[idx].append(v)

    out: list[float | None] = []
    for values in buckets:
        if not values:
            out.append(None)
        elif reducer == "mean":
            out.append(sum(values) / len(values))
        elif reducer == "max":
            out.append(max(values))
        else:  # pragma: no cover - internal guard
            raise ValueError(f"unknown reducer {reducer!r}")
    return out


def _interpolate_linear(values: list[float | None], max_gap: int) -> list[float | None]:
    """Fill interior gaps of at most ``max_gap`` missing minutes linearly."""
    out = list(values)
    known = [i for i, v in enumerate(values) if v is not None]
    for left, right in itertools.pairwise(known):
        missing = right - left - 1
        if 0 < missing <= max_gap:
            v_left = values[left]
            v_right = values[right]
            assert v_left is not None and v_right is not None
            span = right - left
            for step in range(1, missing + 1):
                out[left + step] = v_left + (v_right - v_left) * step / span
    return out


def _hold_last(values: list[float | None], max_gap: int) -> list[float | None]:
    """Hold the previous value forward for at most ``max_gap`` missing minutes."""
    out = list(values)
    last: float | None = None
    run = 0
    for idx, value in enumerate(values):
        if value is not None:
            last = value
            run = 0
        else:
            run += 1
            if last is not None and run <= max_gap:
                out[idx] = last
    return out


def _parse_fixture(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise FixtureValidationError(f"fixture not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise FixtureValidationError(f"fixture is not valid JSON: {exc}") from exc


def adapt_fixture(fixture: Any, *, allow_fallback: bool = False) -> AdapterResult:
    """Resample and fill one validated fixture into minute-level rows.

    Raises:
        FixtureValidationError: malformed fixture.
        SummaryOnlySpO2Error: ``spo2Source == "summary"``.
        MissingVitalError: SpO2 or HR absent/empty, or HRV absent without
            ``allow_fallback``.
        EmptyNightError: no minute has complete numeric vitals.
    """
    parsed = validate_fixture(fixture)
    channels: dict[str, list[tuple[datetime, float]]] = parsed["channels"]

    if parsed["spo2_source"] == "summary":
        raise SummaryOnlySpO2Error(
            "SpO2 is summary-only (spo2Source=summary); refusing to spread one "
            "value across the night"
        )
    if parsed["spo2_source"] == "absent" or not channels.get("spo2"):
        raise MissingVitalError("SpO2 channel is absent or empty")

    if not channels.get("hr"):
        raise MissingVitalError("HR channel is absent or empty")

    sleep_start: datetime = parsed["sleep_start"]
    sleep_end: datetime = parsed["sleep_end"]
    grid_start = _floor_minute(sleep_start)
    bucket_count = math.ceil((sleep_end - grid_start).total_seconds() / 60)
    if bucket_count <= 0:
        raise FixtureValidationError("sleep window is shorter than one minute")

    spo2_values = _bucket_samples(
        channels["spo2"], sleep_start, sleep_end, grid_start, bucket_count, "mean"
    )
    hr_values = _bucket_samples(
        channels["hr"], sleep_start, sleep_end, grid_start, bucket_count, "mean"
    )

    spo2_filled = _hold_last(spo2_values, MAX_FILL_MINUTES)
    hr_filled = _interpolate_linear(hr_values, MAX_FILL_MINUTES)

    hrv_channel = channels.get("hrv") or []
    if parsed["hrv_source"] == "nightly-summary":
        if not hrv_channel:
            raise MissingVitalError(
                "HRV nightly summary requested but channels.hrv is absent or empty"
            )
        summary_value = sum(v for _t, v in hrv_channel) / len(hrv_channel)
        hrv_filled: list[float | None] = [summary_value] * bucket_count
        hrv_source = "nightly-summary"
    elif parsed["hrv_source"] == "readings" and hrv_channel:
        hrv_values = _bucket_samples(
            hrv_channel, sleep_start, sleep_end, grid_start, bucket_count, "mean"
        )
        hrv_filled = _hold_last(hrv_values, MAX_FILL_MINUTES)
        hrv_source = "readings"
    else:
        if not allow_fallback:
            raise MissingVitalError(
                "HRV channel is absent or empty; pass --allow-fallback to use "
                f"the publisher's {FALLBACK_HRV_MS:g} ms fallback"
            )
        hrv_filled = [FALLBACK_HRV_MS] * bucket_count
        hrv_source = "fallback-35"

    if parsed["motion_source"] == "absent" or not channels.get("motion"):
        motion_filled: list[float | None] = [0.0] * bucket_count
    else:
        motion_values = _bucket_samples(
            channels["motion"], sleep_start, sleep_end, grid_start, bucket_count, "max"
        )
        motion_filled = [v if v is not None else 0.0 for v in motion_values]

    rows: list[dict[str, Any]] = []
    for minute_idx in range(bucket_count):
        spo2 = spo2_filled[minute_idx]
        hr = hr_filled[minute_idx]
        hrv = hrv_filled[minute_idx]
        motion = motion_filled[minute_idx]
        if spo2 is None or hr is None or hrv is None or motion is None:
            continue
        # Never serialise NaN/blank vitals; omit the row instead.
        if not all(math.isfinite(x) for x in (spo2, hr, hrv, motion)):
            continue
        rows.append(
            {
                "minute": minute_idx,
                "spo2": spo2,
                "hr": hr,
                "hrv": hrv,
                "motion": motion,
                "event": UNLABELED_EVENT,
            }
        )

    if not rows:
        raise EmptyNightError("no minute in the sleep window has complete numeric vitals")

    return AdapterResult(night=parsed["night"], hrv_source=hrv_source, rows=tuple(rows))


def render_csv(rows: tuple[dict[str, Any], ...] | list[dict[str, Any]]) -> str:
    """Render rows to the deterministic minute-level CSV contract string."""
    lines = [",".join(CSV_COLUMNS)]
    for row in rows:
        lines.append(
            f"{int(row['minute'])},{row['spo2']:.1f},{row['hr']:.1f},"
            f"{row['hrv']:.1f},{row['motion']:.2f},{row['event']}"
        )
    return "\n".join(lines) + "\n"


def write_csv(rows: tuple[dict[str, Any], ...] | list[dict[str, Any]], output: Path) -> None:
    """Write the rendered CSV to ``output`` with LF line endings."""
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(render_csv(rows).encode("utf-8"))


def adapt_file(
    input_path: Path, output_path: Path, *, allow_fallback: bool = False
) -> AdapterResult:
    """Read a fixture JSON file, adapt it and write the minute-level CSV."""
    fixture = _parse_fixture(Path(input_path))
    result = adapt_fixture(fixture, allow_fallback=allow_fallback)
    write_csv(result.rows, Path(output_path))
    return result


def main(argv: list[str] | None = None) -> int:
    """CLI entry point: fixture JSON → minute-level CSV; non-zero on refusal."""
    parser = argparse.ArgumentParser(
        prog="python -m garmin.adapter",
        description="Normalise a Garmin Venu 3 night fixture into the publisher CSV contract.",
    )
    parser.add_argument("--input", required=True, type=Path, help="fixture JSON path")
    parser.add_argument("--output", required=True, type=Path, help="minute-level CSV path")
    parser.add_argument(
        "--allow-fallback",
        action="store_true",
        help=f"accept the {FALLBACK_HRV_MS:g} ms HRV fallback when HRV is absent",
    )
    args = parser.parse_args(argv)

    try:
        result = adapt_file(args.input, args.output, allow_fallback=args.allow_fallback)
    except AdapterError as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    print(f"hrvSource: {result.hrv_source}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
