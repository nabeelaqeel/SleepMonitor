"""Label CIQ live rows sleep/awake from Garmin's recorded sleep window.

Post-hoc analysis only: appends a derived ``phase`` column (``sleep`` when
``sleepStart <= ts < sleepEnd``, else ``awake``) to the CIQ rows. It never
modifies ``event`` and is not a tier/classification input. The window comes
from Garmin's Personal API ``dailySleep`` (raw JSON with
``sleepStartTimestampGMT``/``sleepEndTimestampGMT`` epoch milliseconds UTC, or
the normalised fixture's ``source.sleepStart``/``source.sleepEnd``) or from
explicit ``--sleep-start``/``--sleep-end`` ISO timestamps.

Usage:

    # Database path (psycopg2 imported lazily)
    python -m garmin.ciq_sleep_label --session-id <uuid> \\
        --database-url "$DATABASE_URL" \\
        --daily-sleep data/garmin/2026-12-23.json --out labelled.csv

    # CSV export path (stdlib only)
    psql "$DATABASE_URL" -c "\\copy (SELECT seq, ts, published_at, spo2, \\
        heart_rate, hrv, motion, tier, qos FROM readings WHERE session_id = \\
        '<uuid>' ORDER BY seq) TO 'session.csv' CSV HEADER"
    python -m garmin.ciq_sleep_label --rows-csv session.csv \\
        --daily-sleep data/garmin/2026-12-23.json --out labelled.csv

    # Explicit window
    python -m garmin.ciq_sleep_label --rows-csv session.csv \\
        --sleep-start 2026-12-22T23:00:00Z --sleep-end 2026-12-23T07:00:00Z

Row CSV needs at least ``seq`` and ``ts``; ``ts`` is UTC (tz-aware values are
converted to UTC, naive values are treated as UTC). Without ``--out`` the CSV
goes to stdout and the summary to stderr; with ``--out`` the summary is on
stdout. Exit code 2 on a missing/invalid window, rows or arguments.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import os
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

CSV_REQUIRED_COLUMNS = ("seq", "ts")
DB_COLUMNS = (
    "seq",
    "ts",
    "published_at",
    "spo2",
    "heart_rate",
    "hrv",
    "motion",
    "tier",
    "qos",
)
DB_QUERY = (
    f"SELECT {', '.join(DB_COLUMNS)} FROM readings "
    "WHERE session_id = %s ORDER BY seq"
)
PHASES = ("sleep", "awake")
METRIC_COLUMNS: dict[str, tuple[str, ...]] = {
    "hr": ("heart_rate", "heartRate", "hr"),
    "hrv": ("hrv",),
    "spo2": ("spo2",),
}


class SleepLabelError(Exception):
    """Named failure for invalid inputs, windows or persistence errors."""


def _parse_iso_utc(value: Any, label: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise SleepLabelError(f"{label} must be a non-empty ISO-8601 string")
    text = value.strip()
    if text[-1] in {"Z", "z"}:
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise SleepLabelError(f"{label} is not a valid ISO-8601 time: {value!r}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def parse_row_ts(value: Any) -> datetime:
    """Parse a row ``ts`` as an aware UTC datetime (naive treated as UTC)."""
    if isinstance(value, datetime):
        parsed = value
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)
    return _parse_iso_utc(value, "row ts")


def _parse_gmt_ms(value: Any, field: str) -> datetime:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SleepLabelError(f"dailySleep is missing numeric {field}")
    try:
        return datetime.fromtimestamp(float(value) / 1000.0, UTC)
    except (OverflowError, OSError, ValueError) as exc:
        raise SleepLabelError(f"dailySleep {field} is out of range: {value!r}") from exc


def _validate_window(start: datetime, end: datetime) -> None:
    if end <= start:
        raise SleepLabelError("invalid sleep window: sleepEnd must be after sleepStart")


def load_sleep_window_from_data(data: Any, source: str = "daily-sleep") -> tuple[datetime, datetime]:
    """Extract the UTC sleep window from raw dailySleep JSON or a normalised fixture."""
    if isinstance(data, list):
        if len(data) == 1 and isinstance(data[0], dict):
            data = data[0]
        else:
            raise SleepLabelError(f"{source} must be a JSON object or a single-element list")
    if not isinstance(data, dict):
        raise SleepLabelError(f"{source} must be a JSON object")

    fixture_source = data.get("source")
    if isinstance(fixture_source, dict) and (
        "sleepStart" in fixture_source or "sleepEnd" in fixture_source
    ):
        if "sleepStart" not in fixture_source or "sleepEnd" not in fixture_source:
            raise SleepLabelError(
                f"{source} fixture source is missing sleepStart or sleepEnd"
            )
        start = _parse_iso_utc(fixture_source["sleepStart"], "source.sleepStart")
        end = _parse_iso_utc(fixture_source["sleepEnd"], "source.sleepEnd")
    elif "sleepStartTimestampGMT" in data or "sleepEndTimestampGMT" in data:
        start = _parse_gmt_ms(data.get("sleepStartTimestampGMT"), "sleepStartTimestampGMT")
        end = _parse_gmt_ms(data.get("sleepEndTimestampGMT"), "sleepEndTimestampGMT")
    else:
        raise SleepLabelError(
            f"{source} has neither source.sleepStart/sleepEnd nor "
            "sleepStartTimestampGMT/sleepEndTimestampGMT"
        )
    _validate_window(start, end)
    return start, end


def load_sleep_window_file(path: Path) -> tuple[datetime, datetime]:
    target = Path(path)
    try:
        text = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise SleepLabelError(f"could not read --daily-sleep {target}: {exc}") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SleepLabelError(f"--daily-sleep is not valid JSON: {exc}") from exc
    return load_sleep_window_from_data(data, source=str(target))


def classify_phase(ts: datetime, sleep_start: datetime, sleep_end: datetime) -> str:
    """Half-open window rule: sleep when sleep_start <= ts < sleep_end."""
    parsed = ts
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    parsed = parsed.astimezone(UTC)
    return "sleep" if sleep_start <= parsed < sleep_end else "awake"


def load_rows_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    target = Path(path)
    try:
        with target.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            fieldnames = [name for name in (reader.fieldnames or []) if name is not None]
            if not fieldnames:
                raise SleepLabelError(f"rows CSV {target} has no header row")
            missing = [col for col in CSV_REQUIRED_COLUMNS if col not in fieldnames]
            if missing:
                raise SleepLabelError(
                    f"rows CSV {target} missing required column(s): {', '.join(missing)}"
                )
            rows: list[dict[str, str]] = []
            for raw_row in reader:
                rows.append(
                    {
                        name: ""
                        if raw_row.get(name) is None
                        else str(raw_row.get(name, ""))
                        for name in fieldnames
                    }
                )
    except FileNotFoundError as exc:
        raise SleepLabelError(f"rows CSV not found: {target}") from exc
    except OSError as exc:
        raise SleepLabelError(f"could not read rows CSV {target}: {exc}") from exc
    return fieldnames, rows


def _format_db_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        parsed = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")
    return str(value)


def load_rows_db(session_id: str, database_url: str) -> tuple[list[str], list[dict[str, str]]]:
    """Read one session's readings from Postgres; psycopg2 is imported lazily."""
    try:
        parsed_id = uuid.UUID(str(session_id))
    except (ValueError, AttributeError, TypeError) as exc:
        raise SleepLabelError(f"--session-id must be a UUID, got {session_id!r}") from exc
    try:
        import psycopg2
    except ImportError as exc:
        raise SleepLabelError(
            "psycopg2 is required for the --session-id database path; "
            "export the rows to CSV instead"
        ) from exc
    try:
        conn = psycopg2.connect(str(database_url), connect_timeout=5)
    except (psycopg2.Error, OSError, ValueError) as exc:
        raise SleepLabelError(f"could not connect to database: {exc}") from exc
    try:
        with conn, conn.cursor() as cur:
            cur.execute(DB_QUERY, (str(parsed_id),))
            raw_rows = cur.fetchall()
    except psycopg2.Error as exc:
        raise SleepLabelError(f"reading session {parsed_id} failed: {exc}") from exc
    finally:
        conn.close()
    rows = [
        {column: _format_db_value(value) for column, value in zip(DB_COLUMNS, row, strict=True)}
        for row in raw_rows
    ]
    return list(DB_COLUMNS), rows


def label_rows(
    fieldnames: list[str],
    rows: list[dict[str, str]],
    sleep_start: datetime,
    sleep_end: datetime,
) -> tuple[list[str], list[dict[str, str]]]:
    """Append ``phase`` to each row, preserving every other column untouched."""
    out_fields = [name for name in fieldnames if name != "phase"] + ["phase"]
    labeled: list[dict[str, str]] = []
    for index, row in enumerate(rows, start=1):
        try:
            ts = parse_row_ts(row.get("ts"))
        except SleepLabelError as exc:
            raise SleepLabelError(f"row {index}: {exc}") from exc
        out_row = {name: row.get(name, "") for name in fieldnames if name != "phase"}
        out_row["phase"] = classify_phase(ts, sleep_start, sleep_end)
        labeled.append(out_row)
    return out_fields, labeled


def render_labeled_csv(fieldnames: list[str], rows: list[dict[str, str]]) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(
        buffer, fieldnames=fieldnames, extrasaction="ignore", lineterminator="\n"
    )
    writer.writeheader()
    for row in rows:
        writer.writerow({name: row.get(name, "") for name in fieldnames})
    return buffer.getvalue()


def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        text = str(value).strip()
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            return None
    return number if math.isfinite(number) else None


def _metric_value(row: dict[str, str], columns: tuple[str, ...]) -> float | None:
    for column in columns:
        if column in row:
            return _to_float(row[column])
    return None


def _phase_stats(
    rows: list[dict[str, str]], phase: str
) -> tuple[int, dict[str, float | None]]:
    subset = [row for row in rows if row.get("phase") == phase]
    means: dict[str, float | None] = {}
    for metric, columns in METRIC_COLUMNS.items():
        values = [
            value
            for row in subset
            if (value := _metric_value(row, columns)) is not None
        ]
        means[metric] = sum(values) / len(values) if values else None
    return len(subset), means


def render_summary(rows: list[dict[str, str]]) -> str:
    """Rows total plus per-phase count and mean hr/hrv/spo2."""
    total = len(rows)
    n_sleep = sum(1 for row in rows if row.get("phase") == "sleep")
    n_awake = total - n_sleep
    lines = [f"rows: {total} (sleep={n_sleep}, awake={n_awake})"]
    for phase in PHASES:
        count, means = _phase_stats(rows, phase)

        def fmt(value: float | None) -> str:
            return "n/a" if value is None else f"{value:.1f}"

        lines.append(
            f"{phase}: n={count} hr={fmt(means['hr'])} "
            f"hrv={fmt(means['hrv'])} spo2={fmt(means['spo2'])}"
        )
    return "\n".join(lines)


def _resolve_sleep_window(args: argparse.Namespace) -> tuple[datetime, datetime]:
    explicit = args.sleep_start is not None or args.sleep_end is not None
    if explicit:
        if args.sleep_start is None or args.sleep_end is None:
            raise SleepLabelError("--sleep-start and --sleep-end must be provided together")
        start = _parse_iso_utc(args.sleep_start, "--sleep-start")
        end = _parse_iso_utc(args.sleep_end, "--sleep-end")
        _validate_window(start, end)
        return start, end
    if args.daily_sleep is None:
        raise SleepLabelError(
            "missing sleep window: pass --daily-sleep FILE or --sleep-start/--sleep-end"
        )
    return load_sleep_window_file(args.daily_sleep)


def _load_rows(args: argparse.Namespace) -> tuple[list[str], list[dict[str, str]]]:
    if args.rows_csv is not None and args.session_id is not None:
        raise SleepLabelError("provide either --rows-csv or --session-id, not both")
    if args.rows_csv is not None:
        return load_rows_csv(args.rows_csv)
    if args.session_id is not None:
        dsn = args.database_url or os.environ.get("DATABASE_URL")
        if not dsn:
            raise SleepLabelError("--database-url is required with --session-id")
        return load_rows_db(args.session_id, dsn)
    raise SleepLabelError("no input rows: pass --rows-csv FILE or --session-id UUID")


def _write_csv(path: Path, csv_text: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(csv_text.encode("utf-8"))
    except OSError as exc:
        raise SleepLabelError(f"could not write --out {path}: {exc}") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m garmin.ciq_sleep_label",
        description=(
            "Append a derived phase (sleep/awake) to CIQ rows using Garmin's "
            "recorded sleep window."
        ),
    )
    parser.add_argument("--rows-csv", type=Path, help="CIQ rows CSV (columns at least seq,ts)")
    parser.add_argument("--session-id", help="readings.session_id UUID in Postgres")
    parser.add_argument(
        "--database-url",
        help="Postgres DSN for --session-id (defaults to DATABASE_URL env)",
    )
    parser.add_argument(
        "--daily-sleep",
        type=Path,
        help="raw dailySleep JSON or normalised Garmin fixture carrying the sleep window",
    )
    parser.add_argument("--sleep-start", help="explicit sleep window start (ISO-8601 UTC)")
    parser.add_argument("--sleep-end", help="explicit sleep window end (ISO-8601 UTC)")
    parser.add_argument("--out", type=Path, help="output CSV path (default stdout)")
    args = parser.parse_args(argv)

    try:
        sleep_start, sleep_end = _resolve_sleep_window(args)
        fieldnames, rows = _load_rows(args)
        out_fields, labeled = label_rows(fieldnames, rows, sleep_start, sleep_end)
        csv_text = render_labeled_csv(out_fields, labeled)
        if args.out is not None:
            _write_csv(args.out, csv_text)
            summary_stream: TextIO = sys.stdout
        else:
            sys.stdout.write(csv_text)
            summary_stream = sys.stderr
    except SleepLabelError as exc:
        print(f"SleepLabelError: {exc}", file=sys.stderr)
        return 2
    print(render_summary(labeled), file=summary_stream)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
