"""Run a post-night AI recommendation.

CLI:
    .venv-dev/bin/python -m ai.recommend --session-id <uuid>
    .venv-dev/bin/python -m ai.recommend --session-id <uuid> --publish

Reads the completed session from Postgres, computes the nightly features, runs
the trained model and optionally publishes the non-diagnostic guidance band.
"""

from __future__ import annotations

import argparse
import json
import math
from datetime import UTC, datetime, timedelta

import pandas as pd

from .classifier import load as load_classifier
from .config import load_config
from .mqtt import publish, recommendation_topic
from .nightly_adapter import (
    _session_duration_hours,
    _session_quality,
    get_recommendation,
    session_to_nightly_features,
)
from .session_loader import latest_session_for_patient, session_readings


def _json_safe(value):
    """Coerce a nested result into strict-JSON-safe native values.

    Nightly features may carry numpy scalars and NaN (missing channels). NaN is
    not valid JSON, so it (and any non-finite float) becomes null — otherwise
    json.dumps would emit bare NaN, which brokers and phone-side JSON parsers
    can silently reject.
    """
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, dict):
        # keys too: numpy scalars as keys raise in json.dumps ("keys must be str")
        return {k if isinstance(k, str) else str(k): _json_safe(v)
                for k, v in value.items()}
    # numpy scalars (np.int64 / np.float32 / np.bool_ are not native subclasses)
    if type(value).__module__.startswith("numpy"):
        return _json_safe(value.item())
    # datetimes / pandas Timestamps anything else → string
    return str(value)


def _readings_window(readings: list[dict]) -> dict | None:
    """First → last reading timestamps, for the exported report's recording
    window line. Timestamps are UTC ISO strings; None when there's no window."""
    stamps = [
        pd.to_datetime(
            reading.get("timestamp", reading.get("ts")),
            errors="coerce",
            utc=True,
        )
        for reading in readings
    ]
    stamps = [ts for ts in stamps if pd.notna(ts)]
    if len(stamps) < 2:
        return None
    return {
        "start": stamps[0].isoformat(),
        "end": stamps[-1].isoformat(),
    }


def recommendation_payload(result: dict) -> dict:
    """Shape the message the app will consume on patient/<patient_uuid>/recommendation.

    Beyond the band itself the payload carries everything the app's nightly
    "Sleep Pattern Report" export needs (nightly features + per-channel
    coverage meta, recording window, model metadata), so the report never has
    to re-derive anything phone-side.
    """
    return {
        "sessionId": result.get("session_id"),
        "patientId": result.get("patient_id"),
        "band": result.get("band"),
        "p_positive": _json_safe(result.get("p_positive")),
        "thresholdFlagged": result.get("flagged_positive"),
        "threshold": _json_safe(result.get("threshold")),
        "nightly": _json_safe(result.get("nightly")) or {},
        "window": _json_safe(result.get("window")),
        "modelVersion": result.get("model_version"),
        "trainedOn": result.get("trained_on"),
        "disclaimer": result.get("disclaimer"),
        "computedAt": datetime.now(UTC).isoformat(),
    }


def _timed_readings(readings: list[dict], epoch_seconds: int) -> list[dict]:
    """Copy stored readings onto a synthetic UTC epoch timeline (row_index * epoch_seconds)."""
    base = datetime.now(UTC).replace(microsecond=0)
    timed = []
    for index, reading in enumerate(readings):
        ts = (base + timedelta(seconds=index * epoch_seconds)).isoformat()
        entry = dict(reading)
        entry["timestamp"] = ts
        entry["ts"] = ts
        timed.append(entry)
    return timed


def latest_recommendation_for_patient(patient_id: str) -> dict | None:
    """Build the real post-night payload from the patient's most recent stored session, or None when none exists."""
    session_id = latest_session_for_patient(patient_id, missing_ok=True)
    if session_id is None:
        return None
    readings = session_readings(session_id)
    if not readings:
        return None

    cfg = load_config()
    timed = _timed_readings(readings, cfg.features.epoch_seconds)
    window = _readings_window(readings)
    result = get_recommendation(
        timed,
        session_id=session_id,
        patient_id=patient_id,
    )
    if result.get("band"):
        result["session_id"] = session_id
        result["patient_id"] = patient_id
        result["window"] = window
        return recommendation_payload(result)

    error = (result.get("nightly") or {}).get("error") or "quality gate rejected session"
    nightly = session_to_nightly_features(
        timed,
        session_id=session_id,
        patient_id=patient_id,
    )
    clf = load_classifier()
    pred = clf.predict_full(pd.DataFrame([nightly])[clf.feature_names])
    result = {
        **pred,
        "nightly": nightly,
        "session_id": session_id,
        "patient_id": patient_id,
        "window": window,
    }
    payload = recommendation_payload(result)

    duration_hours = _session_duration_hours(timed)
    quality = _session_quality(timed, cfg)
    coverage, max_gap_seconds = quality if quality is not None else (None, None)
    payload["limitedData"] = True
    payload["quality"] = _json_safe({
        "limitedData": True,
        "reason": error,
        "readingsCount": len(readings),
        "durationHours": duration_hours,
        "coverage": coverage,
        "maxGapSeconds": max_gap_seconds,
        "minTstHours": cfg.min_tst_h,
        "minValidReadingCoverage": cfg.features.min_valid_reading_coverage,
        "maxAllowedGapSeconds": cfg.features.max_gap_seconds,
    })
    return payload


def main() -> int:
    """CLI entry: build the payload for the requested session (or the patient's
    latest), print it, and publish to patient/<patient_uuid>/recommendation when --publish."""
    parser = argparse.ArgumentParser(description="Post-night AI recommendation")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--session-id", help="UUID of a specific session")
    group.add_argument("--patient-id", help="UUID of the patient; uses that patient's latest session")
    parser.add_argument("--publish", action="store_true",
                        help="publish the result to patient/<patient_uuid>/recommendation")
    parser.add_argument("--topic", default=None,
                        help="MQTT topic override (default: patient/<patient_uuid>/recommendation)")
    parser.add_argument("--qos", type=int, default=1, choices=[0, 1, 2],
                        help="MQTT QoS (1 by default)")
    parser.add_argument("--retain", action="store_true",
                        help="retain the message so late subscribers see it")
    args = parser.parse_args()

    session_id = args.session_id or latest_session_for_patient(args.patient_id)

    readings = session_readings(session_id)
    if not readings:
        print(f"No readings found for session {session_id}", file=__import__("sys").stderr)
        return 1

    patient_id = args.patient_id or readings[0].get("patient_id")
    result = get_recommendation(
        readings,
        session_id=session_id,
        patient_id=patient_id,
    )
    result["window"] = _readings_window(readings)
    payload = recommendation_payload(result)
    if args.publish:
        topic = recommendation_topic(patient_id, args.topic)
        publish(topic, payload, qos=args.qos, retain=args.retain)
        print(json.dumps({
            "topic": topic,
            "qos": args.qos,
            "retain": args.retain,
            "payload": payload,
        }, indent=2, default=str))
    else:
        print(json.dumps(payload, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
