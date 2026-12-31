"""Connect IQ HTTPS → MQTT bridge (Stage 2 of the live watch source).

The watch cannot open MQTT sockets; it POSTs 1-min rows over HTTPS through
Garmin Connect Mobile (no custom headers, hence the bearer token may ride in
the JSON body). This module authenticates the patient, requires the device to
be bound to them (same registry as /devices/bind), rate-limits per device,
classifies with publisher/tier_rules.py (the single source of truth) and
publishes the publisher's payload shape to patient/<id>/... on the broker.

MQTT config mirrors the other services: MQTT_HOST (default localhost for the
host-venv local broker; AWS compose sets broker per .env.development),
MQTT_PORT (1883), MQTT_USER/MQTT_PASSWORD override, else per-patient derived
credentials from MQTT_AUTH_SECRET (matching the locked broker ACL), else
anonymous. A broker failure answers 503 — the collector queue retries non-200
rows by design.

Session id mapping: the watch mints ids like `ciq-<time>-<timer>-<rand>`, but
`sessions.session_id` is `UUID`. Every inbound `sessionId` must be a non-empty
string of at most 80 characters and is mapped deterministically with
`uuid5(NAMESPACE_URL, "sleepmonitor-ciq:" + raw)`. All published payloads
(readings and session start/end) carry the mapped UUID so ingest can persist
them and the rows/events share one session id.

Reading payloads omit `stats`: ingest derives session_stats from readings and
the bridge keeps no cross-request session state.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal, TypeVar

import paho.mqtt.client as mqtt
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field, ValidationError, field_validator

from api.db import get_device
from api.mqtt_auth import credentials_for_user
from api.security import decode_token

log = logging.getLogger("api.ciq")
router = APIRouter()


def _import_classify() -> Callable[[float, float, float, float], tuple[str, str, int]]:
    """Import classify from publisher/tier_rules.py.

    benchmark/run_benchmark.py inserts publisher/ itself on sys.path for its
    top-level `import tier_rules`; that makes publisher.py shadow the
    namespace package `publisher`. Bare `pytest` collects ai/ and benchmark/
    before tests/, so the entry is already there when api.main loads. Drop it
    for the retry and restore sys.path afterwards.
    """
    try:
        from publisher.tier_rules import classify
        return classify
    except ModuleNotFoundError:
        publisher_dir = Path(__file__).resolve().parents[1] / "publisher"
        saved_path = list(sys.path)
        sys.path[:] = [
            entry for entry in sys.path
            if entry and Path(entry).resolve() != publisher_dir
        ]
        sys.modules.pop("publisher", None)
        try:
            from publisher.tier_rules import classify
            return classify
        finally:
            sys.path[:] = saved_path


classify = _import_classify()

# ~1 row/min per device cadence; 55 s tolerates watch flush jitter while still
# rejecting a second row inside the same minute. Only successful publishes
# consume the window so a 503 retry is never blocked as a rate-limit hit.
RATE_LIMIT_SECONDS = 55.0
_last_accepted_at: dict[str, float] = {}


def _now() -> float:
    """Injectable monotonic clock for the rate limiter (tests monkeypatch it)."""
    return time.monotonic()


RAW_SESSION_ID_MAX = 80


def _validate_raw_session_id(value: str) -> str:
    if not value.strip():
        raise ValueError("sessionId must be a non-empty string")
    return value


def _session_uuid(raw_session_id: str) -> str:
    """Map the watch's raw sessionId to the UUID sessions.session_id expects."""
    return str(
        uuid.uuid5(uuid.NAMESPACE_URL, "sleepmonitor-ciq:" + raw_session_id)
    )


class CiqReadingRequest(BaseModel):
    token: str | None = None
    sessionId: str = Field(min_length=1, max_length=RAW_SESSION_ID_MAX)
    deviceId: str = Field(min_length=1, max_length=100)
    seq: int = Field(ge=1)
    elapsedSec: int = Field(ge=0)
    spo2: float = Field(ge=0, le=100)
    hr: float = Field(gt=0)
    hrv: float = Field(ge=0)
    motion: float = Field(ge=0)
    event: Literal["unlabeled"]

    _check_session_id = field_validator("sessionId")(_validate_raw_session_id)


class CiqSessionRequest(BaseModel):
    token: str | None = None
    sessionId: str = Field(min_length=1, max_length=RAW_SESSION_ID_MAX)
    deviceId: str = Field(min_length=1, max_length=100)
    event: Literal["start", "end"]
    totalReadings: int | None = Field(default=None, ge=0)
    reason: str | None = Field(default=None, max_length=500)

    _check_session_id = field_validator("sessionId")(_validate_raw_session_id)


ModelT = TypeVar("ModelT", bound=BaseModel)


async def _parse_json_body(request: Request, model: type[ModelT]) -> ModelT:
    """Parse the raw JSON body regardless of Content-Type.

    The watch's Communications.makeWebRequest cannot send custom headers, and
    without :headers it labels a POST body as application/x-www-form-urlencoded
    even though the body is JSON. FastAPI 0.162 rejects that content type before
    validation, so bypass its body parsing and validate the raw bytes here.
    """
    try:
        data = json.loads(await request.body())
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(
            status_code=422, detail="Request body must be valid JSON"
        ) from None
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail=jsonable_encoder(exc.errors(include_context=False)),
        ) from None


async def _reading_request(request: Request) -> CiqReadingRequest:
    return await _parse_json_body(request, CiqReadingRequest)


async def _session_request(request: Request) -> CiqSessionRequest:
    return await _parse_json_body(request, CiqSessionRequest)


def _require_patient_token(body_token: str | None, authorization: str) -> dict:
    """Authenticate from the body `token` or a Bearer header.

    The Venu 3 cannot send custom headers alongside a POST body (Stage 0), so
    the collector puts the bearer token in the JSON body; Authorization:
    Bearer remains supported for tests and non-watch clients.
    """
    token = (body_token or "").strip()
    if not token:
        if authorization.lower().startswith("bearer "):
            token = authorization[7:].strip()
        elif authorization:
            raise HTTPException(
                status_code=401,
                detail="Authorization: Bearer <token> header required",
            )
    if not token:
        raise HTTPException(
            status_code=401,
            detail=(
                "Bearer token required — send it in the body `token` field or "
                "an Authorization: Bearer <token> header"
            ),
        )
    claims = decode_token(token)
    if claims is None:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    if claims.get("role") != "patient":
        raise HTTPException(
            status_code=403, detail="Only patients publish CIQ data"
        )
    if not str(claims.get("sub") or "").strip():
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    return claims


def _require_bound_device(patient_id: str, device_id: str) -> None:
    """Unknown and another patient's device both refuse with 403.

    Same ownership rule as /devices/bind; the two cases share one detail so
    the registry cannot be probed for which device ids exist.
    """
    device = get_device(device_id)
    if device is None or str(device["patient_id"]) != patient_id:
        raise HTTPException(
            status_code=403, detail="Device is not bound to this patient"
        )


def _check_rate_limit(device_id: str) -> None:
    last = _last_accepted_at.get(device_id)
    if last is None:
        return
    elapsed = _now() - last
    if elapsed < RATE_LIMIT_SECONDS:
        retry = RATE_LIMIT_SECONDS - elapsed
        raise HTTPException(
            status_code=429,
            detail=(
                "Rate limit exceeded — at most one CIQ reading per minute per "
                f"device (retry in {retry:.0f} s)"
            ),
        )


def _now_ms() -> int:
    return int(time.time() * 1000)


def _now_iso() -> str:
    return datetime.now(UTC).strftime("%I:%M %p")


def _patient_topic(patient_id: str, *segments: str) -> str:
    return "/".join(("patient", patient_id, *segments))


def _resolve_mqtt_credentials(patient_id: str) -> tuple[str, str] | None:
    """Explicit MQTT_USER/MQTT_PASSWORD override > derived patient credential > anonymous."""
    user = os.getenv("MQTT_USER", "")
    if user:
        return user, os.getenv("MQTT_PASSWORD", "")
    secret = os.getenv("MQTT_AUTH_SECRET", "").strip()
    if secret:
        creds = credentials_for_user("patient", patient_id, secret)
        if creds:
            return creds["username"], creds["password"]
    return None


def publish_mqtt(patient_id: str, topic: str, payload: dict, qos: int) -> None:
    """Publish one JSON payload on a short-lived MQTTv5 client; raises on failure.

    One connection per message: CIQ rows arrive ~1/min per device, and a
    shared paho client would need reconnect/locking state across FastAPI's
    worker threads. Tests monkeypatch this function so no broker is touched.
    """
    host = os.getenv("MQTT_HOST", "localhost")
    port = int(os.getenv("MQTT_PORT", "1883"))
    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id=f"sleep-api-ciq-{uuid.uuid4().hex[:12]}",
        protocol=mqtt.MQTTv5,
    )
    creds = _resolve_mqtt_credentials(patient_id)
    if creds:
        client.username_pw_set(*creds)
    client.connect(host, port, keepalive=30)
    client.loop_start()
    try:
        info = client.publish(topic, json.dumps(payload), qos=qos)
        info.wait_for_publish(timeout=5)
        if not info.is_published():
            raise TimeoutError("MQTT publish timed out")
    finally:
        client.loop_stop()
        client.disconnect()


def _publish(patient_id: str, topic: str, payload: dict, qos: int) -> None:
    try:
        publish_mqtt(patient_id, topic, payload, qos)
    except Exception:
        log.warning("CIQ bridge publish failed on %s", topic, exc_info=True)
        raise HTTPException(
            status_code=503, detail="MQTT broker unavailable — retry later"
        ) from None


@router.post("/ciq/reading")
def ciq_reading(
    req: Annotated[CiqReadingRequest, Depends(_reading_request)],
    authorization: str = Header(default=""),
):
    """Validate one watch row, classify it, and publish it to the broker."""
    claims = _require_patient_token(req.token, authorization)
    patient_id = str(claims["sub"])
    _require_bound_device(patient_id, req.deviceId)
    _check_rate_limit(req.deviceId)

    tier, reason, qos = classify(req.spo2, req.hr, req.hrv, req.motion)
    topic = _patient_topic(patient_id, "sleep", tier.lower())
    payload = {
        "sessionId": _session_uuid(req.sessionId),
        "patientId": patient_id,
        "deviceId": req.deviceId,
        "seq": req.seq,
        "publishedAt": _now_ms(),
        "tier": tier,
        "spo2": round(req.spo2, 1),
        "heartRate": round(req.hr, 1),
        "hrv": round(req.hrv, 1),
        "motion": round(req.motion, 2),
        "timestamp": _now_iso(),
        "reason": reason,
        "qos": qos,
        "topic": topic,
    }
    _publish(patient_id, topic, payload, qos)
    _last_accepted_at[req.deviceId] = _now()
    return {"ok": True, "tier": tier, "qos": qos}


@router.post("/ciq/session")
def ciq_session(
    req: Annotated[CiqSessionRequest, Depends(_session_request)],
    authorization: str = Header(default=""),
):
    """Publish a session start/end event with the publisher's lifecycle shape."""
    claims = _require_patient_token(req.token, authorization)
    patient_id = str(claims["sub"])
    _require_bound_device(patient_id, req.deviceId)

    topic = _patient_topic(patient_id, "session", req.event)
    payload: dict = {
        "sessionId": _session_uuid(req.sessionId),
        "event": req.event,
        "patientId": patient_id,
        "deviceId": req.deviceId,
    }
    if req.event == "start":
        payload["startedAt"] = _now_ms()
    else:
        payload["endedAt"] = _now_ms()
        if req.totalReadings is not None:
            payload["totalReadings"] = req.totalReadings
        if req.reason:
            payload["reason"] = req.reason
    _publish(patient_id, topic, payload, 1)
    return {"ok": True, "event": req.event, "qos": 1}
