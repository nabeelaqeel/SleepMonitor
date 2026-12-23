"""Fetch one Garmin Connect night via the Personal API and normalise it.

Auth flow per the official Garmin Personal API docs
(https://developer.garmin.com/gc-developer-program/personal/personal-api/):
POST the Personal API key to the token endpoint with an ``ApiKey`` header,
then call the data endpoints with the returned bearer token. Raw responses
stay in the gitignored ``data/garmin/raw/`` directory; the fixture written to
``data/garmin/`` is rebuilt from whitelisted measurements only (no account
identifiers, device IDs, names, emails or tokens).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from datetime import date as date_type
from pathlib import Path
from typing import Any

from garmin import adapter as garmin_adapter

DEFAULT_BASE_URL = "https://personal.connectapi.garmin.com"
TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"
DEFAULT_TIMEOUT = 30.0
DEVICE_NAME = "Garmin Venu 3"

# Verified endpoint paths from the official python client
# (https://github.com/garmin/connect-personal-api-python) and Swagger docs.
DATA_ENDPOINTS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("sleep", "/sleep-service/sleep/dailySleep", ("date",)),
    ("heart_rate", "/wellness-service/wellness/dailyHeartRate", ("date",)),
    ("spo2", "/wellness-service/wellness/daily/spo2acclimation/{date}", ()),
    ("hrv", "/hrv-service/hrv/{date}", ()),
    (
        "daily_summaries",
        "/usersummary-service/v2/dailysummaries",
        ("startDate", "endDate"),
    ),
)

# Garmin sleepLevels activityLevel mapping (community-documented, unverified:
# the captured Personal API dailySleep response carried durations only).
_STAGE_NAMES = {0: "deep", 1: "light", 2: "rem", 3: "awake"}

Transport = Callable[[str, str, dict[str, str], float], tuple[int, bytes]]


class FetchError(Exception):
    """Named failure for credential, HTTP or response-shape problems."""


def _urllib_transport(
    method: str, url: str, headers: dict[str, str], timeout: float
) -> tuple[int, bytes]:
    request = urllib.request.Request(url, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except urllib.error.URLError as exc:
        raise FetchError(f"could not reach Garmin Personal API: {exc.reason}") from exc


def load_api_key(env_file: Path | None = None) -> str:
    """Read ``GARMIN_API_KEY`` from the environment or the root ``.env.development``.

    Raises:
        FetchError: when the key is missing or empty. The message never
            contains any credential value.
    """
    env_value = os.environ.get("GARMIN_API_KEY")
    if env_value and env_value.strip():
        return _unquote(env_value.strip())

    path = env_file if env_file is not None else Path(__file__).resolve().parents[1] / ".env.development"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        lines = []
    for line in lines:
        stripped = line.strip()
        if not stripped.startswith("GARMIN_API_KEY="):
            continue
        value = _unquote(stripped.split("=", 1)[1].strip())
        if value:
            return value
    raise FetchError(
        "GARMIN_API_KEY is not set — add it to the repo-root .env.development "
        "or export it in the environment"
    )


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        return value[1:-1]
    return value


def _check_status(status: int, label: str) -> None:
    if 200 <= status < 300:
        return
    if status in (401, 403):
        hint = "authentication failed — check GARMIN_API_KEY / token validity"
    elif status == 429:
        hint = "rate limited by Garmin Personal API — retry later"
    elif status >= 500:
        hint = "Garmin Personal API server error — retry later"
    else:
        hint = "unexpected response"
    raise FetchError(f"{label} failed with HTTP {status}: {hint}")


def exchange_api_key(
    api_key: str,
    *,
    base_url: str = DEFAULT_BASE_URL,
    timeout: float = DEFAULT_TIMEOUT,
    transport: Transport | None = None,
) -> str:
    """Exchange a Personal API key for a short-lived bearer token."""
    send = transport or _urllib_transport
    status, body = send(
        "POST",
        f"{base_url.rstrip('/')}{TOKEN_PATH}",
        {"Accept": "*/*", "Authorization": f"ApiKey {api_key}"},
        timeout,
    )
    _check_status(status, "token exchange")
    token = body.decode("utf-8", errors="replace").strip()
    if not token or token.count(".") != 2:
        raise FetchError("token exchange returned an empty or non-JWT token")
    return token


def fetch_raw(
    calendar_date: str,
    token: str,
    *,
    base_url: str = DEFAULT_BASE_URL,
    timeout: float = DEFAULT_TIMEOUT,
    transport: Transport | None = None,
) -> dict[str, Any]:
    """GET the verified Personal API endpoints for one calendar date.

    Raises:
        FetchError: on any HTTP or JSON decoding failure; messages name the
            endpoint and status but never the token.
    """
    send = transport or _urllib_transport
    base = base_url.rstrip("/")
    headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}
    raw: dict[str, Any] = {}
    for name, template, params in DATA_ENDPOINTS:
        path = template.format(date=calendar_date)
        query = urllib.parse.urlencode({param: calendar_date for param in params})
        url = f"{base}{path}" + (f"?{query}" if query else "")
        status, body = send("GET", url, headers, timeout)
        _check_status(status, f"{name} request")
        try:
            raw[name] = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise FetchError(f"{name} response was not valid JSON") from exc
    return raw


def save_raw(raw: dict[str, Any], raw_dir: Path, calendar_date: str) -> Path:
    """Write raw API responses under ``<raw_dir>/<calendar_date>/`` (gitignored)."""
    target = Path(raw_dir) / calendar_date
    target.mkdir(parents=True, exist_ok=True)
    for name in sorted(raw):
        (target / f"{name}.json").write_text(
            json.dumps(raw[name], indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    return target


def _iso_from_ms(value: Any, field: str) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise FetchError(f"sleep response is missing numeric {field}")
    return (
        datetime.fromtimestamp(float(value) / 1000.0, UTC)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _parse_garmin_time(value: Any) -> tuple[datetime, str] | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        parsed = datetime.fromtimestamp(float(value) / 1000.0, UTC)
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip())
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        parsed = parsed.astimezone(UTC)
    else:
        return None
    return parsed, parsed.isoformat().replace("+00:00", "Z")


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _spo2_channel(
    sleep: dict[str, Any], spo2: dict[str, Any], sleep_start: datetime, sleep_end: datetime
) -> tuple[str, list[dict[str, Any]]]:
    singles = spo2.get("spO2SingleValues")
    if isinstance(singles, list) and singles:
        return "samples", _row_pairs(singles, sleep_start, sleep_end)

    hourly = spo2.get("spO2HourlyAverages")
    if isinstance(hourly, list) and hourly:
        return "samples", _row_pairs(hourly, sleep_start, sleep_end)

    for value in (
        sleep.get("averageSpO2Value"),
        spo2.get("averageSpO2"),
        spo2.get("avgSleepSpO2"),
    ):
        if _is_number(value):
            return "summary", []
    return "absent", []


def _row_pairs(
    rows: list[Any], sleep_start: datetime, sleep_end: datetime
) -> list[dict[str, Any]]:
    """Parse Garmin column arrays like ``[timestamp_ms, value, ...]``."""
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, list) or len(row) < 2:
            continue
        parsed = _parse_garmin_time(row[0])
        if parsed is None or not _is_number(row[1]):
            continue
        dt, iso = parsed
        if sleep_start <= dt < sleep_end:
            out.append({"t": iso, "v": float(row[1])})
    out.sort(key=lambda sample: sample["t"])
    return out


def _hr_channel(
    heart_rate: dict[str, Any], sleep_start: datetime, sleep_end: datetime
) -> list[dict[str, Any]]:
    return _row_pairs(heart_rate.get("heartRateValues") or [], sleep_start, sleep_end)


def _hrv_channel(
    hrv: dict[str, Any], sleep_start: datetime, sleep_end: datetime, sleep_start_iso: str
) -> tuple[str, list[dict[str, Any]]]:
    readings = hrv.get("hrvReadings")
    if isinstance(readings, list) and readings:
        # HRV reading entries carry hrvValue and readingTimeGMT (string).
        samples: list[dict[str, Any]] = []
        for entry in readings:
            if not isinstance(entry, dict):
                continue
            parsed = _parse_garmin_time(entry.get("readingTimeGMT"))
            value = entry.get("hrvValue")
            if parsed is None or not _is_number(value):
                continue
            dt, iso = parsed
            if sleep_start <= dt < sleep_end:
                samples.append({"t": iso, "v": float(value)})
        samples.sort(key=lambda sample: sample["t"])
        return "readings", samples

    summary = hrv.get("hrvSummary") if isinstance(hrv.get("hrvSummary"), dict) else {}
    avg = summary.get("lastNightAvg")
    if _is_number(avg):
        return "nightly-summary", [{"t": sleep_start_iso, "v": float(avg)}]
    return "absent", []


def _motion_channel(
    sleep: dict[str, Any], sleep_start: datetime, sleep_end: datetime
) -> tuple[str, list[dict[str, Any]]]:
    movement = sleep.get("sleepMovement")
    if not isinstance(movement, list) or not movement:
        return "absent", []
    samples: list[dict[str, Any]] = []
    for entry in movement:
        if not isinstance(entry, dict):
            continue
        raw_t = entry.get("startGMT", entry.get("timestampGMT"))
        value = entry.get("activityLevel", entry.get("value"))
        parsed = _parse_garmin_time(raw_t)
        if parsed is None or not _is_number(value):
            continue
        dt, iso = parsed
        if sleep_start <= dt < sleep_end:
            samples.append({"t": iso, "v": float(value)})
    if not samples:
        return "absent", []
    samples.sort(key=lambda sample: sample["t"])
    return "epochs", samples


def _stages_channel(sleep: dict[str, Any]) -> list[dict[str, Any]]:
    levels = sleep.get("sleepLevels")
    if not isinstance(levels, list):
        return []
    stages: list[dict[str, Any]] = []
    for entry in levels:
        if not isinstance(entry, dict):
            continue
        start = _parse_garmin_time(entry.get("startGMT"))
        end = _parse_garmin_time(entry.get("endGMT"))
        level = entry.get("activityLevel")
        if start is None or end is None or not _is_number(level):
            continue
        name = _STAGE_NAMES.get(round(float(level)))
        if name is None:
            continue
        stages.append({"start": start[1], "end": end[1], "stage": name})
    stages.sort(key=lambda stage: stage["start"])
    return stages


def normalise_night(raw: dict[str, Any], calendar_date: str) -> dict[str, Any]:
    """Build a redacted adapter fixture from raw Personal API responses.

    Only whitelisted measurements and timestamps are copied; identifiers,
    device IDs, profile fields, locations and tokens never enter the fixture.
    """
    sleep = raw.get("sleep")
    if not isinstance(sleep, dict) or not sleep:
        raise FetchError(f"no sleep data returned for {calendar_date}")
    sleep_start_iso = _iso_from_ms(sleep.get("sleepStartTimestampGMT"), "sleepStartTimestampGMT")
    sleep_end_iso = _iso_from_ms(sleep.get("sleepEndTimestampGMT"), "sleepEndTimestampGMT")
    sleep_start = datetime.fromisoformat(sleep_start_iso)
    sleep_end = datetime.fromisoformat(sleep_end_iso)
    if sleep_end <= sleep_start:
        raise FetchError("sleep response has an invalid sleep window")

    heart_rate = raw.get("heart_rate") if isinstance(raw.get("heart_rate"), dict) else {}
    spo2 = raw.get("spo2") if isinstance(raw.get("spo2"), dict) else {}
    hrv = raw.get("hrv") if isinstance(raw.get("hrv"), dict) else {}

    spo2_source, spo2_samples = _spo2_channel(sleep, spo2, sleep_start, sleep_end)
    hr_samples = _hr_channel(heart_rate, sleep_start, sleep_end)
    hrv_source, hrv_samples = _hrv_channel(hrv, sleep_start, sleep_end, sleep_start_iso)
    motion_source, motion_samples = _motion_channel(sleep, sleep_start, sleep_end)

    night = sleep.get("calendarDate")
    if not isinstance(night, str) or not night.strip():
        night = calendar_date

    return {
        "night": night,
        "source": {
            "device": DEVICE_NAME,
            "method": "personal-api",
            "sleepStart": sleep_start_iso,
            "sleepEnd": sleep_end_iso,
            "spo2Source": spo2_source,
            "hrvSource": hrv_source,
            "motionSource": motion_source,
        },
        "channels": {
            "spo2": spo2_samples,
            "hr": hr_samples,
            "hrv": hrv_samples,
            "motion": motion_samples,
            "stages": _stages_channel(sleep),
        },
    }


def write_fixture(fixture: dict[str, Any], out_dir: Path) -> Path:
    """Write the normalised fixture as deterministic pretty JSON."""
    path = Path(out_dir) / f"{fixture['night']}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(fixture, indent=2) + "\n", encoding="utf-8")
    return path


def _parse_date(value: str) -> str:
    try:
        return date_type.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise FetchError(f"--date must be YYYY-MM-DD, got {value!r}") from exc


def main(argv: list[str] | None = None) -> int:
    """CLI: fetch one night via the Personal API, normalise and adapt it."""
    parser = argparse.ArgumentParser(
        prog="python -m garmin.fetch_personal_api",
        description="Fetch a Garmin Connect night via the Personal API and write a fixture + CSV.",
    )
    parser.add_argument("--date", required=True, help="sleep calendar date (YYYY-MM-DD)")
    parser.add_argument("--out-dir", default="data/garmin", type=Path)
    parser.add_argument("--raw-dir", default="data/garmin/raw", type=Path)
    parser.add_argument(
        "--allow-fallback",
        action="store_true",
        help="pass through the adapter's 35 ms HRV fallback when HRV is absent",
    )
    args = parser.parse_args(argv)

    try:
        calendar_date = _parse_date(args.date)
        api_key = load_api_key()
        token = exchange_api_key(api_key)
        raw = fetch_raw(calendar_date, token)
        raw_path = save_raw(raw, args.raw_dir, calendar_date)
        fixture = normalise_night(raw, calendar_date)
        fixture_path = write_fixture(fixture, args.out_dir)
        print(f"fetched: {calendar_date} ({', '.join(sorted(raw))})")
        print(f"raw: {raw_path}")
        print(
            f"fixture: {fixture_path} (spo2Source={fixture['source']['spo2Source']}, "
            f"hrvSource={fixture['source']['hrvSource']}, "
            f"motionSource={fixture['source']['motionSource']}, "
            f"spo2={len(fixture['channels']['spo2'])}, hr={len(fixture['channels']['hr'])}, "
            f"hrv={len(fixture['channels']['hrv'])}, motion={len(fixture['channels']['motion'])})"
        )
        result = garmin_adapter.adapt_fixture(fixture, allow_fallback=args.allow_fallback)
    except garmin_adapter.AdapterError as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    except FetchError as exc:
        print(f"FetchError: {exc}", file=sys.stderr)
        return 2

    csv_path = Path(args.out_dir) / f"{fixture['night']}.csv"
    garmin_adapter.write_csv(result.rows, csv_path)
    print(f"hrvSource: {result.hrv_source}")
    print(f"csv: {csv_path} ({len(result.rows)} rows)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
